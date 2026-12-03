#!/usr/bin/env bash
# =============================================================================
# audit-repo.sh — аудит git-репозитория перед публикацией. ТОЛЬКО ЧТЕНИЕ: ничего не меняет и не отправляет.
#
# Отвечает на три вопроса:
#   1. Что уже опубликовано и нет ли в ИСТОРИИ секретов, личных данных или служебных файлов
#      (в том числе в файлах, удалённых поздними коммитами, и в сообщениях коммитов).
#   2. Совпадает ли GitHub с тем, что вы ожидаете (список файлов на сервере, форки, secret scanning).
#   3. Что попадёт в коммит/push прямо сейчас (в том числе незаполненные шаблоны OWNER и <COPYRIGHT HOLDER>).
#
#   ./audit-repo.sh              полный отчёт (код возврата 1, если есть КРИТИЧНЫЕ находки)
#   ./audit-repo.sh --quiet      только находки (для хука pre-push)
#   ./audit-repo.sh --remote     обязательно сверить с GitHub через gh (по умолчанию — если gh и origin доступны)
#   ./audit-repo.sh --no-remote  не обращаться к сети
#   ./audit-repo.sh --strict     считать ВНИМАНИЕ тоже ошибкой
#
# Значения секретов в отчёт не попадают: совпавший фрагмент заменяется на <скрыто>.
# =============================================================================
set -u -o pipefail

QUIET=0; REMOTE=auto; STRICT=0
usage() { sed -n '3,/^# =====/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
for a in "$@"; do
    case $a in
        --quiet) QUIET=1 ;;
        --remote) REMOTE=1 ;;
        --no-remote) REMOTE=0 ;;
        --strict) STRICT=1 ;;
        -h|--help) usage 0 ;;
        *) echo "Неизвестная опция: $a" >&2; usage 2 ;;
    esac
done

git rev-parse --is-inside-work-tree >/dev/null 2>&1 || { echo "Это не git-репозиторий" >&2; exit 2; }
cd "$(git rev-parse --show-toplevel)" || exit 2

CRIT=0; WARN=0
h1()   { ((QUIET)) || printf '\n== %s ==\n' "$*"; }
say()  { ((QUIET)) || printf '  %s\n' "$*"; }
ok()   { ((QUIET)) || printf '  [ ok ] %s\n' "$*"; }
crit() { CRIT=$((CRIT + 1)); printf '  [КРИТИЧНО] %s\n' "$*"; }
warn() { WARN=$((WARN + 1)); printf '  [ВНИМАНИЕ] %s\n' "$*"; }

HAS_COMMITS=0; git rev-parse --verify -q HEAD >/dev/null && HAS_COMMITS=1

# --- что считается файлами проекта (держать в синхроне с белым списком в .gitignore) ---
ALLOWED='^(\.gitignore|\.github(/workflows(/ci\.yml)?)?|LICENSE|README\.md|CHANGELOG\.md|CONTRIBUTING\.md|SECURITY\.md|backup\.sh|restore\.sh|tg_upload\.py|tui\.py|bu_config\.py|audit-repo\.sh|backup\.conf\.example|backup\.env\.example|telegram\.toml\.example|excludes\.default\.txt|requirements(-dev)?\.txt|pytest\.ini|docs(/DOCUMENTATION\.md|/img(/tui-[a-z]+\.svg)?)?|tests(/[A-Za-z0-9_]+\.(py|sh))?)$'
# --- файлы, которых в репозитории быть не должно никогда ---
FORBIDDEN='(^|/)telegram\.toml$|\.session(-journal)?$|(^|/)\.secrets(/|$)|(^|/)\.state(/|$)|\.key$|\.pem$|\.age$|(^|/)backup\.env$|(^|/)backup\.conf$|backup\.conf\.bak|(^|/)excludes\.txt$|\.tar\.zst|\.sha256$|(^|/)MANIFEST\.txt$|(^|/)backup\.log|tui\.log|\.tsv$|(^|/)\.venv(/|$)|(^|/)id_(rsa|ed25519|ecdsa)|(^|/)\.env$|\.kdbx$|(^|/)known_hosts$|(^|/)\.gnupg(/|$)|(^|/)\.ssh(/|$)|\.(zip|7z|gz|zst|tar|sqlite3?|db)$'

# --- шаблоны содержимого: id | серьёзность | regex | исключение (известные примеры) | описание | pathspec ---
declare -a P_ID=() P_SEV=() P_RE=() P_EX=() P_DESC=() P_PS=()
pat() { P_ID+=("$1"); P_SEV+=("$2"); P_RE+=("$3"); P_EX+=("$4"); P_DESC+=("$5"); P_PS+=("${6:-}"); }
pat tg-api-hash   crit 'api_hash[[:space:]]*[=:][[:space:]]*["'\'']?[0-9a-fA-F]{32}' '0123456789abcdef0123456789abcdef' 'api_hash Telegram (даёт доступ к приложению аккаунта)'
pat age-secret    crit 'AGE-SECRET-KEY-1[0-9A-Z]{50,}' '' 'приватный ключ age (без него/с ним открываются зашифрованные архивы)'
pat private-key   crit '-----BEGIN [A-Z ]*PRIVATE KEY-----' '' 'приватный ключ (SSH/PGP/TLS)'
pat tg-session    crit '\b1[A-Za-z0-9_-]{250,}={0,2}' '' 'строка сессии Telegram (полный доступ к аккаунту)' ':!*.svg'
pat gh-token      crit 'gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,}' '' 'токен GitHub'
pat aws-key       crit 'AKIA[0-9A-Z]{16}' '' 'ключ AWS'
pat bot-token     crit '[0-9]{8,10}:[A-Za-z0-9_-]{35}' '' 'токен Telegram-бота'
pat secret-assign warn '(password|passwd|secret|token)[[:space:]]*[=:][[:space:]]*["'\''][^"'\'' ]{8,}["'\'']' '' 'присвоение похожее на пароль/токен'
pat home-path     warn '/home/[A-Za-z0-9._-]+/' '/home/(user|demo|runner|name|username|you)/' 'путь с реальным именем пользователя'
pat email         warn '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}' 'noreply|example\.(com|org)|users\.noreply' 'адрес электронной почты'
pat phone         warn '\+[0-9]{10,15}\b' '\+998901234567' 'номер телефона'
pat tg-group-id   warn '-100[0-9]{9,}' '-1001234567890' 'id вашей Telegram-группы'
pat tg-api-id     warn 'api_id[[:space:]]*[=:][[:space:]]*["'\'']?[0-9]{5,}' '1234567|12345' 'api_id (не секрет сам по себе, но идентифицирует ваше приложение)'
# --- личные идентификаторы: логин, имя, часть e-mail из настроек git ---
esc() { printf '%s' "$1" | sed 's/[][\\.*^$()+?{|]/\\&/g'; }
for tok in "$(id -un 2>/dev/null)" "$(git config user.name 2>/dev/null)" "$(git config user.email 2>/dev/null | sed -n 's/@.*//p' | sed 's/^[0-9]*+//')"; do
    if ((${#tok} >= 4)) && [[ $tok != root && $tok != user && $tok != claude ]]; then
        pat "me:$tok" warn "\\b$(esc "$tok")\\b" 'github\.com[/:]|users\.noreply\.github\.com|(^|:)LICENSE:' "ваше имя/логин «$tok» встречается в репозитории (адреса github.com и LICENSE не считаются)"
    fi
done

SEP=$'\x01'
mask() { sed -E "s${SEP}$1${SEP}<скрыто>${SEP}g"; }
where() {  # опубликован ли коммит ($1) на origin
    if git branch -r --contains "$1" 2>/dev/null | grep -q .; then printf 'УЖЕ НА origin'; else printf 'только локально'; fi
}

report_hits() {  # id sev desc hits(rev:path:line:text, уже замаскированные)
    local sev=$2 desc=$3 hits=$4 n first rev loc
    [[ -z $hits ]] && return 0
    hits="$(awk -F: '{rev=$1; path=$2; line=$3; $1=$2=$3=""; k=path":"line":"$0; if(!(k in s)){s[k]=1; print rev":"path":"line}}' <<<"$hits")"
    n=$(wc -l <<<"$hits")
    first=$(head -n1 <<<"$hits"); rev=${first%%:*}
    loc=""; [[ $rev =~ ^[0-9a-f]{40}$ ]] && loc=" — впервые в ${rev:0:8} ($(where "$rev"))"
    if [[ $sev == crit ]]; then crit "$desc: $n совп.$loc"; else warn "$desc: $n совп.$loc"; fi
    head -n6 <<<"$hits" | while IFS= read -r l; do
        if [[ ${l%%:*} =~ ^[0-9a-f]{40}$ ]]; then printf '        %s %s\n' "${l:0:8}" "${l#*:}"; else printf '        %s\n' "$l"; fi
    done
    ((n > 6)) && printf '        … и ещё %d\n' $((n - 6))
    return 0
}

scan_history() {  # по всем коммитам всех веток/тегов
    local i hits revs
    revs="$(git rev-list --all)"
    for i in "${!P_ID[@]}"; do
        local -a ps=(); [[ -n ${P_PS[i]} ]] && ps=("${P_PS[i]}")
        hits="$(while read -r rev; do git grep -nIE --no-color -e "${P_RE[i]}" "$rev" -- . "${ps[@]}" 2>/dev/null; done <<<"$revs" | { [[ -n ${P_EX[i]} ]] && grep -vE -- "${P_EX[i]}" || cat; } | mask "${P_RE[i]}")"
        report_hits "${P_ID[i]}" "${P_SEV[i]}" "${P_DESC[i]}" "$hits"
    done
}

scan_worktree() {  # файлы, которые попадут в коммит: отслеживаемые + неотслеживаемые, не игнорируемые
    local i hits
    for i in "${!P_ID[@]}"; do
        local -a ps=(); [[ -n ${P_PS[i]} ]] && ps=("${P_PS[i]}")
        hits="$(git grep --untracked -nIE --no-color -e "${P_RE[i]}" -- . "${ps[@]}" 2>/dev/null | { [[ -n ${P_EX[i]} ]] && grep -vE -- "${P_EX[i]}" || cat; } | mask "${P_RE[i]}" | sed 's/^/-:/')"
        report_hits "${P_ID[i]}" "${P_SEV[i]}" "${P_DESC[i]}" "$hits"
    done
}

# =============================================================================
if ((HAS_COMMITS)); then
    h1 "1. Репозиторий"
    say "ветки:  $(git for-each-ref --format='%(refname:short)@%(objectname:short)' refs/heads | tr '\n' ' ')"
    say "теги:   $(git tag | tr '\n' ' ' | sed 's/^$/нет/')"
    say "remote: $(git remote -v | awk '{print $1" "$2}' | sort -u | tr '\n' ';' | sed 's/^$/нет/')"
    say "коммитов (все ветки): $(git rev-list --all --count); на origin: $(git rev-list --remotes --count 2>/dev/null)"

    h1 "2. Авторы коммитов (приватность)"
    while read -r cnt who; do
        say "$cnt × $who"
        addr=${who##*<}; addr=${addr%>}
        case $addr in
            noreply@github.com) ;;                                     # так GitHub подписывает коммиты из веб-интерфейса (committer)
            *+@users.noreply.github.com)
                warn "адрес «$addr» без логина: GitHub не привяжет такие коммиты к вашему аккаунту. Должно быть: git config user.email \"<id>+<логин>@users.noreply.github.com\"" ;;
            *@users.noreply.github.com) ;;
            *) warn "в публичной истории виден настоящий адрес: $addr. Для новых коммитов: git config user.email \"<id>+<логин>@users.noreply.github.com\"; а чтобы веб-правки на github.com не раскрывали почту: Settings → Emails → Keep my email addresses private" ;;
        esac
    done < <(git log --all --format='%an <%ae>%n%cn <%ce>' | sort | uniq -c | sort -rn)

    h1 "3. Файлы, которые КОГДА-ЛИБО были в истории (включая удалённые позже)"
    bad=0
    while IFS= read -r path; do
        [[ -z $path ]] && continue
        if [[ $path =~ $FORBIDDEN ]]; then
            c=$(git log --all --diff-filter=A --format='%H' -- "$path" | tail -n1)
            crit "служебный/секретный файл в истории: $path — добавлен в ${c:0:8} ($(where "${c:-HEAD}"))"; bad=1
        elif [[ ! $path =~ $ALLOWED ]]; then
            c=$(git log --all --diff-filter=A --format='%H' -- "$path" | tail -n1)
            warn "неожиданный файл в истории: $path — добавлен в ${c:0:8} ($(where "${c:-HEAD}"))"; bad=1
        fi
    done < <(git rev-list --all --objects | sed -n 's/^[0-9a-f]\{40\} //p' | sort -u)
    ((bad)) || ok "в истории только файлы проекта"

    h1 "4. Крупные и двоичные объекты в истории"
    big="$(git rev-list --all --objects | git cat-file --batch-check='%(objecttype) %(objectsize) %(rest)' | awk '$1=="blob" && $2>1000000 {print $2" "$3}' | sort -rn | head)"
    if [[ -n $big ]]; then warn "объекты крупнее 1 МБ (архивы или данные?):"; sed 's/^/        /' <<<"$big"; else ok "крупных объектов нет"; fi

    h1 "5. Содержимое всей истории (секреты и личные данные)"
    before5=$((CRIT + WARN))
    scan_history
    msgs="$(git log --all --format='%H:msg:0:%s %b' | sed -E 's/^([0-9a-f]{40}):msg:0:/\1:сообщение:0:/')"
    for i in "${!P_ID[@]}"; do
        h="$(grep -E -- "${P_RE[i]}" <<<"$msgs" | { [[ -n ${P_EX[i]} ]] && grep -vE -- "${P_EX[i]}" || cat; } | mask "${P_RE[i]}")"
        report_hits "${P_ID[i]}" "${P_SEV[i]}" "${P_DESC[i]} — в сообщениях коммитов" "$h"
    done
    ((CRIT + WARN == before5)) && ok "совпадений с шаблонами секретов и личных данных нет"
else
    h1 "1. Репозиторий"; say "коммитов ещё нет — проверяю только рабочую папку"
fi

# =============================================================================
if [[ $REMOTE != 0 ]] && git config --get remote.origin.url >/dev/null 2>&1; then
    h1 "6. Сверка с origin / GitHub"
    url=$(git config --get remote.origin.url)     # «сырой» адрес: без подмен url.*.insteadOf
    branch=$(git symbolic-ref --short -q HEAD || echo main)
    reach=1
    if lsout="$(git ls-remote --heads origin "$branch" 2>&1)"; then rsha=$(awk '{print $1}' <<<"$lsout" | head -n1); else rsha=""; reach=0; fi
    if ((!reach)); then
        warn "origin недоступен (сеть, доступ или неверный адрес): сверку с сервером выполнить не удалось — ${lsout%%$'\n'*}"
    elif [[ -z $rsha ]]; then
        say "на origin ветки «$branch» нет (или нет доступа): первый push отправит всю историю целиком"
    elif ((HAS_COMMITS)) && git cat-file -e "$rsha^{commit}" 2>/dev/null; then
        read -r behind ahead < <(git rev-list --left-right --count "$rsha...HEAD")
        say "origin/$branch = ${rsha:0:8}; впереди вас: $ahead коммит(ов), позади: $behind"
        ((behind > 0)) && warn "на сервере есть коммиты, которых нет у вас: push будет отклонён, пока вы не разберётесь (git fetch и сравнить)"
        if ((ahead > 0)); then
            say "коммиты, которые уйдут в push:"; git log --format='        %h %an: %s' "$rsha..HEAD"
            say "изменения относительно origin:"; git diff --name-status "$rsha" HEAD | sed 's/^/        /'
        else
            ok "локальная ветка не опережает origin: нечего отправлять"
        fi
    else
        warn "origin/$branch = ${rsha:0:8}, но этого коммита нет локально: на сервере лежит история, которую вы не видели"
    fi
    if command -v gh >/dev/null 2>&1 && [[ $url == *github.com* ]]; then
        slug=$(sed -E 's#^(https://github\.com/|git@github\.com:)##; s#\.git$##' <<<"$url")
        meta="$(gh api "repos/$slug" -q '[.visibility, .fork, .forks_count, .stargazers_count, .pushed_at]|@tsv' 2>/dev/null)"
        if [[ -n $meta ]]; then
            IFS=$'\t' read -r vis _ forks stars pushed <<<"$meta"
            say "GitHub: $slug · видимость: $vis · форков: $forks · звёзд: $stars · последний push: $pushed"
            [[ $vis == public && $forks != 0 ]] && warn "у публичного репозитория есть форки ($forks): удаление из истории их не затронет — найденные секреты считайте скомпрометированными"
            tree="$(gh api "repos/$slug/git/trees/${branch}?recursive=1" -q '.tree[]|select(.type=="blob")|.path' 2>/dev/null | sort)"
            if [[ -n $tree ]]; then
                bad=0
                while IFS= read -r p; do
                    if [[ $p =~ $FORBIDDEN ]]; then crit "на сервере (ветка $branch) лежит служебный файл: $p"; bad=1
                    elif [[ ! $p =~ $ALLOWED ]]; then warn "на сервере лежит неожиданный файл: $p"; bad=1; fi
                done <<<"$tree"
                ((bad)) || ok "на сервере ($branch) только файлы проекта: $(wc -l <<<"$tree") файлов"
            fi
            alerts="$(gh api "repos/$slug/secret-scanning/alerts" -q 'length' 2>/dev/null)"
            if [[ $alerts =~ ^[0-9]+$ ]]; then
                ((alerts > 0)) && crit "GitHub secret scanning нашёл секретов: $alerts (Security → Secret scanning)" || ok "GitHub secret scanning: оповещений нет"
            else
                say "secret scanning: данные недоступны (включите в Settings → Code security или нет прав)"
            fi
        else
            say "gh не смог получить данные репозитория (нет входа? gh auth status)"
        fi
    else
        say "gh не найден или origin не GitHub: проверка сервера пропущена (дерево файлов на GitHub смотрите вручную)"
    fi
fi

# =============================================================================
h1 "7. Что попадёт в коммит прямо сейчас"
staged=$(git diff --cached --name-only | wc -l)
modified=$(git diff --name-only | wc -l)
untracked=$(git ls-files --others --exclude-standard | wc -l)
say "в индексе: $staged · изменено, не добавлено: $modified · новых (не игнорируемых): $untracked"
bad=0
while IFS= read -r p; do
    [[ -z $p ]] && continue
    if [[ $p =~ $FORBIDDEN ]]; then crit "в коммит попадёт служебный/секретный файл: $p"; bad=1
    elif [[ ! $p =~ $ALLOWED ]]; then warn "в коммит попадёт неожиданный файл: $p"; bad=1; fi
done < <({ git diff --cached --name-only; git diff --name-only; git ls-files --others --exclude-standard; } | sort -u)
((bad)) || ok "все изменения — файлы проекта"
if ((!QUIET)); then
    changes="$(git status --short)"
    if [[ -n $changes ]]; then say "git status --short:"; sed 's/^/        /' <<<"$changes" | head -n 40; else say "рабочая папка чистая"; fi
fi
h1 "8. Содержимое файлов, которые попадут в коммит"
before=$((CRIT + WARN))
scan_worktree
((CRIT + WARN == before)) && ok "совпадений с шаблонами нет"
# шаблоны, которые нужно подставить вручную; при распаковке обновления поверх репозитория они возвращаются
PLACEHOLDERS='github\.com/OW''NER/|<COPYRIGHT HO''LDER>'
ph="$(git grep --untracked -nI -E "$PLACEHOLDERS" -- . ':!audit-repo.sh' 2>/dev/null)"
if [[ -n $ph ]]; then
    warn "не заполнены шаблоны ($(wc -l <<<"$ph") мест): бейджи/ссылки и LICENSE будут сломаны. Для LICENSE: git checkout HEAD -- LICENSE; в остальных файлах подставьте логин GitHub"
    head -n6 <<<"$ph" | sed 's/^/        /'
fi

# =============================================================================
h1 "Итог"
printf '  КРИТИЧНО: %d · ВНИМАНИЕ: %d\n' "$CRIT" "$WARN"
if ((CRIT)); then
    echo "  ❌ НЕ публикуйте. Если находка уже «УЖЕ НА origin» — считайте секрет скомпрометированным (см. docs: «Если секреты попали в репозиторий»)."
    exit 1
fi
if ((STRICT && WARN)); then echo "  ⚠ есть замечания (режим --strict)"; exit 1; fi
((WARN)) && echo "  ⚠ критичного нет, но просмотрите замечания выше" || echo "  ✅ замечаний нет"
exit 0
