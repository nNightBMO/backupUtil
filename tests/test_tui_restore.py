"""Вкладка «Восстановление»: выбор архива, выбор элементов (в т.ч. из одного большого архива), назначение, запуск."""
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("textual")

import tui  # noqa: E402
from test_tui import env, goto, log_text, make_app, run, write_script  # noqa: E402,F401  (env — pytest-фикстура)
from textual.widgets import Button, DataTable, Input, Label, RadioButton, SelectionList, Static, Switch  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def fake_archive(root: Path, name: str, sets: dict[str, int], *, mode="items", encrypted=False, missing=0, source="/x") -> Path:
    """Папка с томами-заглушками: sha256 настоящие, MANIFEST в нашем формате."""
    d = root / name
    d.mkdir(parents=True)
    lines, setlines, n_missing = [], [], missing
    for base, nvol in sets.items():
        for i in range(nvol):
            fn = f"{base}.{i:03d}"
            data = f"{base}{i}".encode()
            lines.append(f"{hashlib.sha256(data).hexdigest()}  {fn}")
            if n_missing > 0:
                n_missing -= 1
            else:
                (d / fn).write_bytes(data)
        setlines.append(f"SET={base}|{nvol}|{nvol * 10}")
    (d / f"{name}.sha256").write_text("\n".join(lines) + "\n")
    (d / "MANIFEST.txt").write_text(
        f"DATE=2026-11-07T10:00:00+05:00\nNAME={name}\nSOURCE={source}\nMODE={mode}\nENCRYPTED={1 if encrypted else 0}\n"
        + "\n".join(setlines) + "\n")
    return d


FAKE_RESTORE = r'''
echo "ARGS: $*"
if [[ " $* " == *" --list "* ]]; then
  echo x >> "$(dirname "$0")/list-calls"
  printf 'whole-p\td\t700006\talpha\nwhole-p\td\t2\tbeta\nwhole-p\tf\t4\tREADME.md\n'
fi
'''


def setup(root: Path, home: Path):
    write_script(root, "restore.sh", FAKE_RESTORE)
    fake_archive(root, "items-p", {"alpha.tar.zst": 2, "beta.tar.zst": 1}, mode="items", source=str(home / "projects"))
    fake_archive(root, "whole-p", {"whole-p.tar.zst": 2}, mode="whole", source=str(home / "projects"))


async def open_res(app, pilot, name):
    await goto(app, pilot, "tab-res")
    t = app.query_one("#res-table", DataTable)
    idx = next(i for i, a in enumerate(app.res_dirs) if a.name == name)
    t.move_cursor(row=idx)
    await pilot.pause(0.3)
    assert app.res_sel.name == name


async def confirm_yes(app, pilot):
    await pilot.pause(0.4)
    await pilot.click("#btn-yes")
    await app.workers.wait_for_complete()
    await pilot.pause(0.3)


def test_lists_archive_dirs_and_sets_with_defaults(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await goto(app, pilot, "tab-res")
            t = app.query_one("#res-table", DataTable)
            rows = {str(t.get_row_at(i)[0]): [str(c) for c in t.get_row_at(i)] for i in range(t.row_count)}
            assert set(rows) == {"items-p", "whole-p"} and rows["items-p"][1:3] == ["items", "2"]
            await open_res(app, pilot, "items-p")
            sl = app.query_one("#res-entries", SelectionList)
            labels = [str(sl.get_option_at_index(i).prompt) for i in range(sl.option_count)]
            assert labels[0].startswith("alpha") and "томов 2" in labels[0] and labels[1].startswith("beta")
            assert app.query_one("#res-target", Input).value == "~/restored/items-p"
    run(scenario())


def test_restore_selected_archive_of_items_dir(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "items-p")
            app.query_one("#res-entries", SelectionList).select("set:alpha")
            await pilot.pause()
            await pilot.click("#res-go")
            await confirm_yes(app, pilot)
            target = str(home / "restored" / "items-p")
            assert f"ARGS: {root / 'items-p'} --to {target} --skip-old --yes --set alpha" in log_text(app)
            assert "✓ Файлы восстановлены в: " + target in log_text(app)
            assert app._active_tab() == "tab-log"
    run(scenario())


def test_whole_archive_list_pick_member_and_cache(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "whole-p")
            await pilot.click("#res-list")
            await app.workers.wait_for_complete()
            await pilot.pause(0.4)
            assert app.res_view == "members" and [e.path for e in app.res_entries] == ["alpha", "beta", "README.md"]
            sl = app.query_one("#res-entries", SelectionList)
            labels = [str(sl.get_option_at_index(i).prompt) for i in range(sl.option_count)]
            assert labels[0] == "▸ alpha/   (683.6 КиБ)" and labels[2] == "· README.md   (4 Б)"
            assert (root / ".state" / "restore-index").is_dir()
            sl.select("m:alpha")
            await pilot.pause()
            await pilot.click("#res-go")
            await confirm_yes(app, pilot)
            assert "--skip-old --yes --set whole-p --member alpha" in log_text(app)
            assert "--list --depth 1" in log_text(app)
            # «назад» и повторное чтение — из кэша, без повторного запуска restore.sh
            await goto(app, pilot, "tab-res")
            await pilot.click("#res-back")
            await pilot.pause(0.2)
            assert app.res_view == "sets"
            await pilot.click("#res-list")
            await app.workers.wait_for_complete()
            await pilot.pause(0.3)
            assert app.res_view == "members"
            assert len((root / "list-calls").read_text().split()) == 1
    run(scenario())


def test_depth_is_passed_to_listing(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "whole-p")
            app.query_one("#res-depth", Input).value = "2"
            await pilot.click("#res-list")
            await app.workers.wait_for_complete()
            await pilot.pause(0.3)
            assert "--list --depth 2" in log_text(app)
    run(scenario())


def test_manual_paths_become_members(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "whole-p")
            app.query_one("#res-manual", Input).value = "alpha, beta/src ,README.md"
            await pilot.pause()
            await pilot.click("#res-go")
            await confirm_yes(app, pilot)
            assert "--member alpha --member beta/src --member README.md" in log_text(app) and "--set" not in log_text(app)
    run(scenario())


def test_restore_everything_when_nothing_selected_in_set_view(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "items-p")
            await pilot.click("#res-go")
            await pilot.pause(0.4)
            assert "всё: 2 архив(ов)" in " ".join(str(l.render()) for l in app.screen.query(Label))   # в подтверждении сказано, что будет восстановлено всё
            await pilot.click("#btn-yes")
            await app.workers.wait_for_complete()
            await pilot.pause(0.3)
            assert "--set" not in log_text(app) and "--member" not in log_text(app)
    run(scenario())


def test_members_view_requires_a_selection(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "whole-p")
            await pilot.click("#res-list")
            await app.workers.wait_for_complete()
            await pilot.pause(0.3)
            await pilot.click("#res-go")
            await pilot.pause(0.4)
            assert not app.screen.query("#btn-yes") and "ARGS: " + str(root / "whole-p") + " --to" not in log_text(app)
    run(scenario())


def test_original_target_is_marked_dangerous_and_passes_yes(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "items-p")
            app.query_one("#res-entries", SelectionList).select("set:beta")
            app.query_one("#dst-orig", RadioButton).value = True
            await pilot.pause()
            await pilot.click("#res-go")
            await pilot.pause(0.4)
            title = str(app.screen.query_one(".dlg-title").render())
            assert "ПОВЕРХ исходной" in title and app.screen.query_one("#btn-yes", Button).variant == "error"
            await pilot.click("#btn-yes")
            await app.workers.wait_for_complete()
            await pilot.pause(0.3)
            assert f"ARGS: {root / 'items-p'} --original --skip-old --yes --set beta" in log_text(app)
            assert "--to" not in log_text(app)
    run(scenario())


def test_overwrite_mode_is_flagged_in_confirmation(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "items-p")
            app.query_one("#res-skip", Switch).value = False
            await pilot.pause()
            await pilot.click("#res-go")
            await pilot.pause(0.4)
            assert app.screen.query_one("#btn-yes", Button).variant == "error"
            await pilot.click("#btn-yes")
            await app.workers.wait_for_complete()
            await pilot.pause(0.3)
            assert "--skip-old" not in log_text(app)
    run(scenario())


def test_cancel_in_confirmation_runs_nothing(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "items-p")
            await pilot.click("#res-go")
            await pilot.pause(0.4)
            await pilot.click("#btn-no")
            await app.workers.wait_for_complete()
            assert "ARGS" not in log_text(app) and "отменено пользователем" in log_text(app)
    run(scenario())


def test_verify_and_test_need_no_confirmation_and_no_target(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "items-p")
            app.query_one("#res-entries", SelectionList).select("set:alpha")
            await pilot.pause()
            await pilot.click("#res-verify")
            await app.workers.wait_for_complete()
            await pilot.pause(0.3)
            assert f"ARGS: {root / 'items-p'} --verify-only --set alpha" in log_text(app)
            await goto(app, pilot, "tab-res")
            await pilot.click("#res-test")
            await app.workers.wait_for_complete()
            await pilot.pause(0.3)
            assert f"ARGS: {root / 'items-p'} --test --set alpha" in log_text(app) and "--to" not in log_text(app)
    run(scenario())


def test_missing_volumes_block_restore_with_hint(env):
    root, home = env
    write_script(root, "restore.sh", FAKE_RESTORE)
    fake_archive(root, "gone", {"a.tar.zst": 3}, missing=2)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "gone")
            assert "не хватает томов: 2" in str(app.query_one("#res-info", Static).render())
            await pilot.click("#res-go")
            await pilot.pause(0.4)
            assert not app.screen.query("#btn-yes") and "ARGS" not in log_text(app)
    run(scenario())


def test_encrypted_archive_needs_existing_key(env, tmp_path):
    root, home = env
    write_script(root, "restore.sh", FAKE_RESTORE)
    fake_archive(root, "sec", {"a.tar.zst.age": 1}, encrypted=True)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "sec")
            await pilot.click("#res-go")
            await pilot.pause(0.4)
            assert not app.screen.query("#btn-yes")                              # ключа нет — не запускаем
            key = tmp_path / "age.key"
            key.write_text("AGE-SECRET-KEY-1X")
            app.query_one("#res-key", Input).value = str(key)
            await pilot.pause()
            await pilot.click("#res-go")
            await confirm_yes(app, pilot)
            assert f"--age-key {key}" in log_text(app)
    run(scenario())


def test_other_folder_added_and_bad_folder_rejected(env, tmp_path):
    root, home = env
    write_script(root, "restore.sh", FAKE_RESTORE)
    downloaded = fake_archive(tmp_path / "downloads", "fromtg", {"x.tar.zst": 1}, mode="whole")

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await goto(app, pilot, "tab-res")
            assert app.query_one("#res-table", DataTable).row_count == 0
            await pilot.click("#res-other")
            await pilot.pause(0.3)
            app.screen.query_one("#prompt-input", Input).value = str(tmp_path)           # здесь нет архивов
            await pilot.press("enter")
            await pilot.pause(0.3)
            assert app.query_one("#res-table", DataTable).row_count == 0
            await pilot.click("#res-other")
            await pilot.pause(0.3)
            app.screen.query_one("#prompt-input", Input).value = str(downloaded)
            await pilot.press("enter")
            await pilot.pause(0.4)
            assert app.query_one("#res-table", DataTable).row_count == 1 and app.res_sel.name == "fromtg"
    run(scenario())


def test_target_outside_home_asks_for_sudo_first(env, tmp_path):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        calls = []

        async def deny():
            calls.append("sudo")
            return False

        app._ensure_sudo = deny
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "items-p")
            app.query_one("#res-target", Input).value = "/srv/restore-here"
            await pilot.pause()
            await pilot.click("#res-go")
            await app.workers.wait_for_complete()
            await pilot.pause(0.3)
            assert calls == ["sudo"] and "ARGS" not in log_text(app) and "sudo не подтверждён" in log_text(app)
    run(scenario())


def test_default_target_follows_selected_archive(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "items-p")
            await pilot.pause(0.3)
            assert app.query_one("#res-target", Input).value == "~/restored/items-p"
            await open_res(app, pilot, "whole-p")
            await pilot.pause(0.3)
            assert app.query_one("#res-target", Input).value == "~/restored/whole-p"      # умолчание обновилось
            await open_res(app, pilot, "items-p")
            await pilot.pause(0.3)
            assert app.query_one("#res-target", Input).value == "~/restored/items-p"
    run(scenario())


def test_target_edit_survives_selection_changes(env):
    root, home = env
    setup(root, home)

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            await open_res(app, pilot, "items-p")
            app.query_one("#res-target", Input).value = "~/мой/путь"
            await pilot.pause()
            await open_res(app, pilot, "whole-p")
            assert app.query_one("#res-target", Input).value == "~/мой/путь"      # вручную введённое не затирается
    run(scenario())


def test_build_restore_command_matrix(tmp_path):
    f, d = tui.build_restore_command, tmp_path / "x"
    sh = str(tmp_path / "restore.sh")
    assert f(tmp_path, d, "restore", target="/t", sets=["a"], members=["a/src", "b"], age_key="/k") == \
        [sh, str(d), "--to", "/t", "--skip-old", "--set", "a", "--member", "a/src", "--member", "b", "--age-key", "/k"]
    assert f(tmp_path, d, "restore", original=True, skip_old=False, yes=True) == [sh, str(d), "--original", "--yes"]
    assert f(tmp_path, d, "test", sets=["a"]) == [sh, str(d), "--test", "--set", "a"]
    assert f(tmp_path, d, "verify") == [sh, str(d), "--verify-only"]
    assert f(tmp_path, d, "list", sets=["a"], depth=2) == [sh, str(d), "--list", "--depth", "2", "--set", "a"]


# =========================================================================== настоящие restore.sh + backup.sh
@pytest.mark.skipif(not shutil.which("zstd"), reason="нужен zstd")
def test_real_end_to_end_restore_one_project_from_big_archive_and_from_items(env):
    root, home = env
    for f in ("backup.sh", "restore.sh", "excludes.default.txt"):
        shutil.copy(REPO / f, root / f)
    (root / "backup.sh").chmod(0o755)
    (root / "restore.sh").chmod(0o755)
    proj = home / "projects"
    for d in ("alpha/src", "beta", "my proj ё"):
        (proj / d).mkdir(parents=True)
    (proj / "alpha/src/main.py").write_text("print('A')\n")
    (proj / "alpha/big.bin").write_bytes(os.urandom(600_000))
    (proj / "beta/b.txt").write_text("B\n")
    (proj / "my proj ё/файл.txt").write_text("юникод\n")
    (proj / "README.md").write_text("top\n")
    (root / "backup.conf").write_text("~/projects | big | whole\n~/projects | split\n", encoding="utf-8")
    (root / "backup.env").write_text('VOLUME_SIZE="300K"\n', encoding="utf-8")
    r = subprocess.run([str(root / "backup.sh"), "build"], cwd=root, capture_output=True, text=True, env={**os.environ})
    assert r.returncode == 0, r.stderr + r.stdout

    async def scenario():
        app = make_app(root)
        async with app.run_test(size=(150, 60)) as pilot:
            # --- один проект из ОДНОГО большого архива
            await open_res(app, pilot, "big")
            await pilot.click("#res-list")
            await app.workers.wait_for_complete()
            await pilot.pause(0.5)
            assert {e.path for e in app.res_entries} == {"alpha", "beta", "my proj ё", "README.md"}
            sizes = {e.path: e.size for e in app.res_entries}
            assert sizes["alpha"] > 600_000 and sizes["README.md"] == 4
            app.query_one("#res-entries", SelectionList).select("m:alpha")
            app.query_one("#res-target", Input).value = str(home / "out-big")
            await pilot.pause()
            await pilot.click("#res-go")
            await confirm_yes(app, pilot)
            assert "завершено успешно" in app.status_texts["#log-status"] and "✓ Файлы восстановлены" in log_text(app)
            # --- один проект из режима «элемент = архив» (имя с пробелами и юникодом)
            await open_res(app, pilot, "split")
            app.query_one("#res-entries", SelectionList).select("set:my_proj_ё")
            app.query_one("#res-target", Input).value = str(home / "out-items")
            await pilot.pause()
            await pilot.click("#res-go")
            await confirm_yes(app, pilot)
            assert "завершено успешно" in app.status_texts["#log-status"]
            # --- проверка и пробная распаковка через интерфейс
            await goto(app, pilot, "tab-res")
            await pilot.click("#res-verify")
            await app.workers.wait_for_complete()
            await pilot.pause(0.4)
            assert "Проверка sha256: завершено успешно" in log_text(app)
    run(scenario())

    out = home / "out-big"
    assert (out / "alpha/src/main.py").read_text() == "print('A')\n"
    assert (out / "alpha/big.bin").read_bytes() == (proj / "alpha/big.bin").read_bytes()
    assert not (out / "beta").exists() and not (out / "README.md").exists() and not (out / "my proj ё").exists()
    assert (home / "out-items/my proj ё/файл.txt").read_text() == "юникод\n"
    assert not (home / "out-items/alpha").exists()
