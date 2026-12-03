"""audit-repo.sh: ловит секреты и личные данные в ИСТОРИИ (в т. ч. в удалённых файлах), сверяет с origin,
показывает, что уйдёт в push; на чистом репозитории молчит. Значения секретов в отчёт не попадают."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="нужен git")

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "audit-repo.sh"

# Тестовые «секреты» собираются из частей: иначе сам файл теста был бы находкой аудита.
HASH = "a1b2c3d4" + "e5f60718" + "293a4b5c" + "6d7e8f90"
AGE = "AGE-SECRET-" + "KEY-1" + "Q" * 60
GH = "ghp" + "_abcdefghijklmnopqrstuvwxyz0123456789AB"
AWS = "AK" + "IAABCDEFGHIJKLMNOP"
REAL_EMAIL = "ivan.testov" + "@" + "gmail.com"
NAME = "Иван" + " Тестов"
MAINTAINER = "Тестовый" + " Мейнтейнер"
HOME_PATH = "/home/" + "alice/projects"
GROUP_ID = "-100" + "1987654321"
API_ID = "81" + "23456"


@pytest.fixture()
def genv(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {**os.environ, "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(home / ".gitconfig"),
            "GIT_TERMINAL_PROMPT": "0"}


def git(cwd, env, *args, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    if check:
        assert r.returncode == 0, f"git {' '.join(args)}: {r.stderr}"
    return r


def audit(cwd, env, *args):
    return subprocess.run(["bash", str(SCRIPT), *args], cwd=cwd, env=env, capture_output=True, text=True)


def init_work(tmp_path, env, email=REAL_EMAIL):
    origin = tmp_path / "origin.git"
    git(tmp_path, env, "init", "-q", "--bare", str(origin))
    work = tmp_path / "work"
    work.mkdir()
    git(work, env, "init", "-q", "-b", "main")
    git(work, env, "config", "user.name", NAME)
    git(work, env, "config", "user.email", email)
    git(work, env, "remote", "add", "origin", str(origin))
    return work, origin


@pytest.fixture()
def leaky(tmp_path, genv):
    """История: секреты «случайно» ушли в 1-м коммите, во 2-м их удалили, 3-й ещё не отправлен."""
    work, origin = init_work(tmp_path, genv)
    shutil.copy(REPO / ".gitignore", work / ".gitignore")
    (work / "README.md").write_text("# проект\n")
    (work / "telegram.toml").write_text(f'[telegram]\napi_id = {API_ID}\napi_hash = "{HASH}"\ngroup = {GROUP_ID}\n')
    (work / ".secrets").mkdir()
    (work / ".secrets" / "tg.session").write_text("sessiondata")
    (work / "keyfile.txt").write_text(AGE + "\n")
    (work / "backup.conf").write_text(f"~/code\n{HOME_PATH}\n")
    (work / "code.tar.zst.000").write_bytes(os.urandom(1_200_000))
    git(work, genv, "add", "-f", "-A")
    git(work, genv, "commit", "-q", "-m", f"first release ({GH})")
    git(work, genv, "rm", "-q", "--cached", "-r", "telegram.toml", ".secrets", "keyfile.txt", "backup.conf", "code.tar.zst.000")
    for f in ("telegram.toml", "keyfile.txt", "backup.conf", "code.tar.zst.000"):
        (work / f).unlink()
    shutil.rmtree(work / ".secrets")
    git(work, genv, "commit", "-q", "-m", "cleanup")
    git(work, genv, "push", "-q", "origin", "main")
    (work / "notes.txt").write_text(AWS + "\n")
    git(work, genv, "add", "-f", "notes.txt")
    git(work, genv, "commit", "-q", "-m", "wip")
    (work / "backup.env").write_text("x\n")
    (work / "random-file.txt").write_text("x\n")
    git(work, genv, "add", "-f", "backup.env", "random-file.txt")
    return work, origin


def test_finds_leaks_in_deleted_files_and_commit_messages(leaky, genv):
    work, _ = leaky
    r = audit(work, genv, "--no-remote")
    out = r.stdout
    assert r.returncode == 1 and "❌ НЕ публикуйте" in out
    for expected in ("telegram.toml", ".secrets/tg.session", "code.tar.zst.000", "backup.conf",           # служебные файлы в истории
                     "api_hash Telegram", "приватный ключ age", "ключ AWS", "токен GitHub", "в сообщениях коммитов",
                     "id вашей Telegram-группы", "путь с реальным именем пользователя", "объекты крупнее 1 МБ"):
        assert expected in out, expected
    assert REAL_EMAIL in out and "noreply" in out                                              # приватность авторов


def test_separates_already_published_from_local_only(leaky, genv):
    out = audit(leaky[0], genv, "--no-remote").stdout
    assert "telegram.toml — добавлен в" in out and "(УЖЕ НА origin)" in out
    assert "notes.txt — добавлен в" in out and "(только локально)" in out


def test_report_never_contains_secret_values(leaky, genv):
    r = audit(leaky[0], genv, "--no-remote")
    assert HASH not in r.stdout + r.stderr and "QQQQQQQQQQ" not in r.stdout + r.stderr and GH not in r.stdout + r.stderr
    assert AWS not in r.stdout


def test_shows_what_will_be_pushed_and_staged_junk(leaky, genv):
    out = audit(leaky[0], genv, "--remote").stdout           # origin — локальный каталог: ls-remote работает без сети
    assert "впереди вас: 1 коммит(ов), позади: 0" in out and "wip" in out and "A\tnotes.txt" in out
    assert "в коммит попадёт служебный/секретный файл: backup.env" in out
    assert "в коммит попадёт неожиданный файл: random-file.txt" in out


def test_pre_push_hook_blocks_the_push(leaky, genv):
    work, _ = leaky
    hook = work / ".git" / "hooks" / "pre-push"
    hook.write_text(f'#!/usr/bin/env bash\nexec bash "{SCRIPT}" --quiet --no-remote\n')
    hook.chmod(0o755)
    r = git(work, genv, "push", "origin", "main", check=False)
    assert r.returncode != 0 and "КРИТИЧНО" in r.stdout + r.stderr
    assert "====" not in r.stdout                                          # в тихом режиме — только находки


def copy_project(dst: Path):
    shutil.copytree(REPO, dst, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".state", ".git", ".venv", "backup.log",
                                                            "telegram.toml", "backup.env", "backup.conf", "excludes.txt"))


@pytest.fixture()
def clean(tmp_path, genv):
    work, origin = init_work(tmp_path, genv, email="12345+tester@users.noreply.github.com")
    shutil.rmtree(work)
    copy_project(work)
    git(work, genv, "init", "-q", "-b", "main")
    git(work, genv, "config", "user.name", MAINTAINER)
    git(work, genv, "config", "user.email", "12345+tester@users.noreply.github.com")
    git(work, genv, "remote", "add", "origin", str(origin))
    git(work, genv, "add", "-A")
    git(work, genv, "commit", "-q", "-m", "Initial public release")
    git(work, genv, "push", "-q", "origin", "main")
    return work


def test_clean_project_gives_no_findings(clean, genv):
    r = audit(clean, genv, "--remote")
    assert r.returncode == 0, r.stdout
    assert "КРИТИЧНО: 0" in r.stdout and "в истории только файлы проекта" in r.stdout
    assert "локальная ветка не опережает origin" in r.stdout


def test_real_email_is_warning_only_and_strict_fails(tmp_path, genv):
    work, _ = init_work(tmp_path, genv)
    shutil.rmtree(work)
    copy_project(work)
    git(work, genv, "init", "-q", "-b", "main")
    git(work, genv, "config", "user.name", MAINTAINER)
    git(work, genv, "config", "user.email", "maintainer@example.org")
    git(work, genv, "add", "-A")
    git(work, genv, "commit", "-q", "-m", "init")
    r = audit(work, genv, "--no-remote")
    assert r.returncode == 0 and "настоящий адрес: maintainer@example.org" in r.stdout and "КРИТИЧНО: 0" in r.stdout
    assert audit(work, genv, "--no-remote", "--strict").returncode == 1


def test_gitignore_allowlist_keeps_data_and_secrets_out(clean, genv):
    """Белый список: что бы ни лежало рядом с кодом, `git add -A` берёт только файлы проекта."""
    (clean / "telegram.toml").write_text(f'api_hash = "{HASH}"\n')
    (clean / ".secrets").mkdir()
    (clean / ".secrets" / "tg.session").write_text("s")
    (clean / ".secrets" / "age.key").write_text(AGE)
    (clean / ".state").mkdir()
    (clean / ".state" / "tui.log").write_text("x")
    (clean / "code").mkdir()
    (clean / "code" / "a.tar.zst.000").write_text("x")
    (clean / "code" / "code.sha256").write_text("x")
    (clean / "backup.conf").write_text("~/code\n")
    (clean / "backup.env").write_text("X=1\n")
    (clean / "backup.log").write_text("x")
    (clean / "docs" / "leak.key").write_text("k")             # даже внутри разрешённых папок
    (clean / "tests" / "telegram.toml").write_text("t")
    git(clean, genv, "add", "-A")
    assert git(clean, genv, "status", "--short").stdout.strip() == ""
    r = audit(clean, genv, "--no-remote")
    assert r.returncode == 0 and "рабочая папка чистая" in r.stdout


def test_not_a_git_repo_is_an_error(tmp_path, genv):
    assert audit(tmp_path, genv).returncode == 2


def commit_as(work, env, author, committer, msg="c"):
    (work / "f.txt").write_text(msg)
    git(work, env, "add", "-f", "f.txt")
    e = {**env, "GIT_AUTHOR_NAME": author[0], "GIT_AUTHOR_EMAIL": author[1], "GIT_COMMITTER_NAME": committer[0],
         "GIT_COMMITTER_EMAIL": committer[1]}
    git(work, e, "commit", "-q", "-m", msg)


def test_github_web_flow_committer_is_not_reported_as_a_leak(tmp_path, genv):
    work, _ = init_work(tmp_path, genv, email="1+t@users.noreply.github.com")
    commit_as(work, genv, ("web", "1+t@users.noreply.github.com"), ("GitHub", "noreply@github.com"))
    r = audit(work, genv, "--no-remote")
    assert "настоящий адрес" not in r.stdout and "КРИТИЧНО: 0" in r.stdout


def test_real_author_email_from_web_edit_gets_a_hint_about_github_setting(tmp_path, genv):
    work, _ = init_work(tmp_path, genv, email="1+t@users.noreply.github.com")
    commit_as(work, genv, ("web", REAL_EMAIL), ("GitHub", "noreply@github.com"))
    out = audit(work, genv, "--no-remote").stdout
    assert f"настоящий адрес: {REAL_EMAIL}" in out and "Keep my email addresses private" in out


def test_noreply_address_without_login_is_flagged(tmp_path, genv):
    work, _ = init_work(tmp_path, genv, email="178778588+@users.noreply.github.com")
    commit_as(work, genv, ("me", "178778588+@users.noreply.github.com"), ("me", "178778588+@users.noreply.github.com"))
    out = audit(work, genv, "--no-remote").stdout
    assert "без логина" in out and "не привяжет такие коммиты" in out and "настоящий адрес" not in out


def test_unfilled_placeholders_are_reported(tmp_path, genv):
    work, _ = init_work(tmp_path, genv, email="1+t@users.noreply.github.com")
    (work / "README.md").write_text("[![CI](https://github.com/" + "OWN" + "ER/backupUtil/actions/workflows/ci.yml/badge.svg)]\n")
    (work / "LICENSE").write_text("Copyright (c) 2026 <COPYRIGHT " + "HOLDER>\n")
    git(work, genv, "add", "-f", "README.md", "LICENSE")
    r = audit(work, genv, "--no-remote")
    assert "не заполнены шаблоны (2 мест)" in r.stdout and "git checkout HEAD -- LICENSE" in r.stdout
    assert r.returncode == 0                                           # неприятно, но не секрет: не критично


def test_history_section_reports_ok_even_when_earlier_sections_warned(tmp_path, genv):
    work, _ = init_work(tmp_path, genv)                               # настоящий email → ВНИМАНИЕ в разделе 2
    commit_as(work, genv, ("me", REAL_EMAIL), ("me", REAL_EMAIL))
    out = audit(work, genv, "--no-remote").stdout
    sec5 = out.split("== 5.")[1].split("==")[1]
    assert "совпадений с шаблонами секретов и личных данных нет" in sec5
