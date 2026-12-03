"""Генерирует SVG-скриншоты TUI для документации: python tests/make_screenshots.py
Данные вымышленные, реальные конфиги и пути не читаются."""
import asyncio
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bu_config as B  # noqa: E402
import tui  # noqa: E402
from textual.widgets import RichLog, Static  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "docs" / "img"


class Demo(tui.Remote):
    async def topics(self, model, log):
        return {1: "General", 11: "Code", 12: "Config", 13: "Documents", 14: "Pictures", 15: "Logs", 16: "Ssh"}

    async def check(self, model, log):
        return "Вход выполнен: Иван (@ivan)\nГруппа: Backups — форум"


def fake_archive(root: Path, name: str, volumes: int, uploaded: int, size: int) -> None:
    d = root / name
    d.mkdir(parents=True)
    lines, recs = [], []
    for i in range(volumes):
        fn = f"a.tar.zst.{i:03d}"
        data = f"{name}{i}".encode()
        with open(d / fn, "wb") as f:                      # разреженный файл: размер настоящий, места на диске почти нет
            f.truncate(size // volumes)
        sha = hashlib.sha256(data).hexdigest()
        lines.append(f"{sha}  {fn}")
        if i < uploaded:
            recs.append(json.dumps({"key": f"-1001234567890|11|{name}/{fn}", "sha256": sha}))
    (d / f"{name}.sha256").write_text("\n".join(lines) + "\n")
    (d / "MANIFEST.txt").write_text(f"DATE=2026-11-07T21:40:00+05:00\nARCHIVE_BYTES={size}\n")
    st = root / ".state"
    st.mkdir(exist_ok=True)
    with open(st / "uploaded.jsonl", "a") as f:
        f.write("\n".join(recs) + ("\n" if recs else ""))


def fake_projects_archive(root: Path) -> None:
    """Директория projects, собранная одним большим архивом (режим whole) — для скриншота восстановления."""
    d = root / "projects"
    d.mkdir()
    lines = []
    for i in range(3):
        fn = f"projects.tar.zst.{i:03d}"
        data = f"projects{i}".encode()
        with open(d / fn, "wb") as f:
            f.truncate(1_800_000_000)
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {fn}")
    (d / "projects.sha256").write_text("\n".join(lines) + "\n")
    (d / "MANIFEST.txt").write_text("DATE=2026-11-07T21:40:00+05:00\nNAME=projects\nSOURCE=/home/user/projects\nMODE=whole\n"
                                    "ENCRYPTED=0\nSET=projects.tar.zst|3|5400000000\n")
    (root / ".state" / "restore-index").mkdir(parents=True, exist_ok=True)


SAMPLE_PROJECTS = [("alpha", "d", 1_820_000_000), ("beta", "d", 312_000_000), ("dotfiles", "d", 4_200_000),
                   ("game-jam", "d", 905_000_000), ("notes", "d", 2_100_000), ("website", "d", 164_000_000),
                   ("TODO.md", "f", 3_400)]


SAMPLE_LOG = [
    ("dim", "════ Сборка и загрузка · 2026-11-08 12:00:00 ════"),
    ("dim", "$ ./backup.sh all"),
    ("info", "2026-11-08 12:00:00 [INFO] === backup.sh all: 6 директор(ий) ==="),
    ("info", "2026-11-08 12:00:03 [INFO] [1/6] code ← ~/code  (режим: каждый элемент — архив; sudo=0 encrypt=0 split=1)"),
    ("info", "2026-11-08 12:00:03 [INFO]   (1/3) projA  (≈1.2GiB)"),
    ("info", "2026-11-08 12:01:41 [INFO]   (2/3) projB  (≈310MiB)"),
    ("warn", "2026-11-08 12:02:10 [WARN]     ./projB: часть файлов менялась во время чтения (tar код 1) — архив создан"),
    ("info", "2026-11-08 12:02:25 [INFO]   (3/3) notes  (≈4.0MiB)"),
    ("ok", "2026-11-08 12:02:27 [INFO] code: готово — архивов 3, всего 612.4MiB. Манифест: ~/backupUtil/code/MANIFEST.txt"),
    ("info", "── code → топик 11: архивов 3, файлов 5"),
    ("ok", "  ✓ notes.tar.zst.000 (1/1) → сообщение 101"),
    ("ok", "  ✓ projA.tar.zst.000 (1/1) → сообщение 102"),
    ("warn", "2026-11-08 12:04:52 [WARN] tg: code/projB.tar.zst.000: FloodWait/SlowMode — жду 14 с и продолжаю"),
]


async def switch(app, pilot, tab: str) -> None:
    await pilot.click(f"#--content-tab-{tab}")   # как у пользователя: клик по заголовку вкладки
    await pilot.pause(0.3)


async def main() -> None:
    tmp = Path(tempfile.mkdtemp())
    home, root = tmp / "home", tmp / "app"
    for d in ("code", "Documents", "Pictures", ".config", ".ssh"):
        (home / d).mkdir(parents=True)
    root.mkdir()
    os.environ["HOME"] = str(home)
    m = B.Model(root)
    m.sources = [B.Source("~/code"), B.Source("~/Documents"), B.Source("~/Pictures"),
                 B.Source("~/.config", whole=True), B.Source("~/.ssh", encrypt=True, whole=True),
                 B.Source("/etc", whole=True)]
    m.env["AGE_RECIPIENT"] = "age1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq"
    m.tg.update(api_id="1234567", api_hash="0" * 32, group="-1001234567890")
    m.ab["log_topic"] = "Logs"
    m.excludes = (Path(__file__).resolve().parent.parent / "excludes.default.txt").read_text(encoding="utf-8")
    m.save()
    fake_archive(root, "code", volumes=5, uploaded=5, size=642_100_000)
    fake_archive(root, "Documents", volumes=2, uploaded=1, size=2_100_000_000)
    fake_archive(root, ".config", volumes=1, uploaded=0, size=88_000_000)
    fake_projects_archive(root)

    app = tui.BackupUtilApp(root, Demo(root))
    async with app.run_test(size=(128, 36)) as pilot:
        await pilot.pause()
        app.save_screenshot("tui-sources.svg", str(OUT))
        await switch(app, pilot, "tab-top")
        await pilot.click("#top-fetch")
        await app.workers.wait_for_complete()
        await pilot.pause()
        app.save_screenshot("tui-topics.svg", str(OUT))
        await switch(app, pilot, "tab-par")
        app.save_screenshot("tui-params.svg", str(OUT))
        await switch(app, pilot, "tab-run")
        app.query_one("#run-dry").value = False
        await pilot.pause(0.3)
        app.save_screenshot("tui-run.svg", str(OUT))
        await switch(app, pilot, "tab-res")
        t = app.query_one("#res-table")
        t.move_cursor(row=next(i for i, a in enumerate(app.res_dirs) if a.name == "projects"))
        await pilot.pause(0.3)
        from bu_config import ListEntry
        app.res_entries = [ListEntry("projects", k, sz, n) for n, k, sz in SAMPLE_PROJECTS]
        app.res_view, app.res_set = "members", "projects"
        app._render_res_entries()
        app.query_one("#res-entries").select("m:alpha")
        app.query_one("#res-entries").select("m:website")
        app.set_status("#res-status", "Элементов на глубине 1: 7. Отметьте нужные и нажмите «Восстановить».")
        await pilot.pause(0.4)
        app.save_screenshot("tui-restore.svg", str(OUT))
        await switch(app, pilot, "tab-log")
        app.query_one("#log-view", RichLog).clear()
        app.log_history.clear()
        for level, text in SAMPLE_LOG:
            app.log_line(level, text)
        app.query_one("#log-progress", Static).update(
            "↑ code/projB.tar.zst.000: 42.7%    769.0/1800.0 МиБ    4.20 МиБ/с  осталось 0:04:06")
        app.set_status("#log-status", "▶ Сборка и загрузка…")
        app.query_one("#log-stop").disabled = False
        await pilot.pause(0.4)
        app.save_screenshot("tui-journal.svg", str(OUT))


if __name__ == "__main__":
    asyncio.run(main())
