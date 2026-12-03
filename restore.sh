#!/usr/bin/env bash
# =============================================================================
# restore.sh — проверить sha256, склеить тома и распаковать (целиком или выборочно).
#
#   ./restore.sh ~/backupUtil/code --to ~/restored/code                 # все архивы директории
#   ./restore.sh ~/backupUtil/code --to /tmp/x --set projA             # один архив (точное имя набора)
#   ./restore.sh ~/backupUtil/projects --to /tmp/x --member projA      # один элемент внутри архива
#   ./restore.sh ~/backupUtil/projects --to /tmp/x --member projA/src --member README.md
#   ./restore.sh ~/backupUtil/projects --list --depth 1                 # что лежит внутри (путь, размер)
#   ./restore.sh ~/backupUtil/etc  --original                           # в исходный путь из MANIFEST.txt
#   ./restore.sh ~/backupUtil/ssh  --to /tmp/x --age-key ~/backupUtil/.secrets/age.key
#   ./restore.sh ~/backupUtil/code --verify-only                        # только sha256
#   ./restore.sh ~/backupUtil/code --test                               # sha256 + прогон через tar -t, без записи
#
# Опции отбора: --set ИМЯ (точно, повторяемо) · --only ПОДСТРОКА · --member ПУТЬ (повторяемо) · --all-sets
# Опции распаковки: --to ПУТЬ | --original · --skip-old (не перезаписывать существующие файлы)
#                   --age-key ФАЙЛ · --sudo / --no-sudo · -y
# Список (--list): строки «набор<TAB>тип(d|f)<TAB>байт<TAB>путь» на глубине --depth (по умолчанию 1);
#                  читает архив целиком, ничего не пишет на диск.
#
# --member работает и в режиме «элемент = архив» (читаются только архивы, подходящие по имени),
# и для директории, собранной одним архивом (--whole): внутри лежат те же пути вида ./элемент/….
# Цель (--to) — это ИСХОДНАЯ директория: содержимое раскладывается так же, как лежало в источнике.
# Папка может быть скачана из Telegram: достаточно томов и файла <имя>.sha256.
# =============================================================================
set -u -o pipefail
shopt -s nullglob

die() { echo "[ERR] $*" >&2; exit 1; }
usage() { sed -n '3,/^# =====/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
safe_name() { local s=${1// /_}; [[ $s == .* ]] && s="dot_${s#.}"; printf '%s' "$s"; }   # как в backup.sh
norm_member() {
    local m=$1
    while [[ $m == ./* ]]; do m=${m#./}; done
    m=${m#/}; m=${m%/}
    [[ -n $m && $m != . ]] || die "Пустой путь в --member"
    printf './%s' "$m"
}

DIR=""; TARGET=""; ORIG=0; KEY=""; USE_SUDO=auto; TEST=0; VERIFY_ONLY=0; YES=0; ONLY=""
LIST=0; DEPTH=1; SKIP_OLD=0; ALL_SETS=0
declare -a WANT_SETS=() MEMBERS=()
while (($#)); do
    case $1 in
        --to)          TARGET=${2:?нужен путь}; shift ;;
        --original)    ORIG=1 ;;
        --only)        ONLY=${2:?нужна подстрока имени}; shift ;;
        --set)         WANT_SETS+=("${2:?нужно имя набора}"); shift ;;
        --member)      MEMBERS+=("$(norm_member "${2:?нужен путь внутри архива}")"); shift ;;
        --all-sets)    ALL_SETS=1 ;;
        --list)        LIST=1 ;;
        --depth)       DEPTH=${2:?нужна глубина}; shift ;;
        --skip-old)    SKIP_OLD=1 ;;
        --age-key)     KEY=${2:?нужен файл ключа}; shift ;;
        --sudo)        USE_SUDO=1 ;;
        --no-sudo)     USE_SUDO=0 ;;
        --test)        TEST=1 ;;
        --verify-only) VERIFY_ONLY=1 ;;
        -y|--yes)      YES=1 ;;
        -h|--help)     usage 0 ;;
        -*)            die "Неизвестная опция: $1" ;;
        *)             [[ -z $DIR ]] && DIR=$1 || die "Лишний аргумент: $1" ;;
    esac
    shift
done
[[ -n $DIR && -d $DIR ]] || usage 1
[[ $DEPTH =~ ^[1-9][0-9]*$ ]] || die "--depth: нужно целое число ≥ 1"
((LIST && ${#MEMBERS[@]})) && die "--list и --member несовместимы"
DIR="$(cd "$DIR" && pwd)"
cd "$DIR" || exit 1

shas=(./*.sha256)
((${#shas[@]} == 1)) || die "В $DIR должен быть ровно один *.sha256 (найдено: ${#shas[@]})"
SHA="${shas[0]#./}"

MODE=""; SRC=""
if [[ -f MANIFEST.txt ]]; then
    MODE="$(sed -n 's/^MODE=//p' MANIFEST.txt | head -n1)"
    SRC="$(sed -n 's/^SOURCE=//p' MANIFEST.txt | head -n1)"
fi

# --- все наборы томов из sha256-файла ---
declare -A SETVOLS=()
declare -a ALLSETS=()
while read -r _ name; do
    name="${name#\*}"
    set="${name%.[0-9][0-9][0-9]}"
    [[ -z ${SETVOLS[$set]:-} ]] && ALLSETS+=("$set")
    SETVOLS[$set]+="$name"$'\n'
done < <(sort -k2,2 "$SHA")
((${#ALLSETS[@]})) || die "В $SHA нет записей"

set_name() { local b=${1%.age}; b=${b%.tar.zst}; printf '%s' "$b"; }   # projA.tar.zst[.age] → projA

# --- отбор: --only (подстрока) и --set (точное имя набора) ---
declare -a SETS=()
for set in "${ALLSETS[@]}"; do
    sn="$(set_name "$set")"
    [[ $ONLY == "" || $set == *"$ONLY"* ]] || continue
    if ((${#WANT_SETS[@]})); then
        hit=0; for w in "${WANT_SETS[@]}"; do [[ $w == "$sn" || $w == "$set" ]] && hit=1; done
        ((hit)) || continue
    fi
    SETS+=("$set")
done
((${#SETS[@]})) || die "Нет архивов${ONLY:+ под «$ONLY»}${WANT_SETS[*]:+ с именами: ${WANT_SETS[*]}}. Доступны: $(for s in "${ALLSETS[@]}"; do set_name "$s"; printf ' '; done)"

# --- для --member: в режиме items читаем только архивы, подходящие по имени элемента ---
set_matches_member() {  # имя_набора ./путь
    local sn=$1 m=${2#./} first fn
    first="${m%%/*}"; fn="$(safe_name "$first")"
    [[ $sn == "$fn" || $sn == "$fn"~* ]]
}
declare -a CAND=()
if ((${#MEMBERS[@]})) && [[ $MODE == items ]] && ((!ALL_SETS)); then
    for set in "${SETS[@]}"; do
        sn="$(set_name "$set")"
        for m in "${MEMBERS[@]}"; do
            if set_matches_member "$sn" "$m"; then CAND+=("$set"); break; fi
        done
    done
    ((${#CAND[@]})) || die "Ни один архив не соответствует --member (имена архивов: $(for s in "${SETS[@]}"; do set_name "$s"; printf ' '; done))"
else
    CAND=("${SETS[@]}")
fi

# --- проверка sha256 (для --list пропускается: он и так читает архив; для остальных — только нужные тома) ---
VERIFY_SETS=("${CAND[@]}")
((VERIFY_ONLY)) && VERIFY_SETS=("${SETS[@]}")
if ((!LIST)); then
    echo "[*] Проверяю sha256: архивов ${#VERIFY_SETS[@]} ($SHA)…"
    tmpsum="$(mktemp)"; errf="$(mktemp)"; trap 'rm -f "$tmpsum" "$errf"' EXIT
    for set in "${VERIFY_SETS[@]}"; do
        while IFS= read -r v; do [[ -n $v ]] && grep -F -- "  $v" "$SHA" >>"$tmpsum"; done <<<"${SETVOLS[$set]}"
    done
    sha256sum -c --quiet -- "$tmpsum" || die "Контрольные суммы не совпали (или тома отсутствуют) — том повреждён или скачан не полностью"
    echo "[OK] Все выбранные тома целы."
    ((VERIFY_ONLY)) && exit 0
else
    errf="$(mktemp)"; trap 'rm -f "$errf"' EXIT
fi

ANY_ENC=0; for set in "${CAND[@]}"; do [[ $set == *.tar.zst.age ]] && ANY_ENC=1; done
if ((ANY_ENC)); then
    [[ -n $KEY && -r $KEY ]] || die "Архив зашифрован age: укажите ключ через --age-key FILE"
    command -v age >/dev/null || die "Нужен age: sudo pacman -S age"
fi
command -v zstd >/dev/null || die "Нужен zstd"

if ((!LIST)); then
    if ((ORIG)); then [[ -n $SRC ]] || die "В MANIFEST.txt нет SOURCE"; TARGET=$SRC; fi
    if ((!TEST)); then [[ -n $TARGET ]] || die "Укажите --to ПУТЬ или --original"; TARGET="$(realpath -m -- "$TARGET")"; fi
fi

pre=()
if [[ $USE_SUDO == auto ]]; then
    if ((EUID != 0)) && [[ -n $TARGET && $TARGET != "$HOME" && $TARGET != "$HOME"/* ]]; then USE_SUDO=1; else USE_SUDO=0; fi
fi
if ((USE_SUDO)); then
    pre=(sudo)
    [[ -n ${BACKUPUTIL_NONINTERACTIVE:-} ]] && pre=(sudo -n)   # из TUI пароль спросить нечем — не зависаем
fi

# --- потоки ---
cat_set() {  # набор → склеенные тома в stdout
    local set=$1 total; local -a V
    mapfile -t V < <(printf '%s' "${SETVOLS[$set]}" | sort -V)
    total="$(stat -c %s -- "${V[@]}" | awk '{s+=$1} END{print s+0}')"
    if command -v pv >/dev/null 2>&1; then cat -- "${V[@]}" | pv -pterb -s "$total"; else cat -- "${V[@]}"; fi
}
dec_stage() { if [[ $1 == *.tar.zst.age ]]; then age -d -i "$KEY"; else cat; fi; }

# tar -tv → «набор тип размер путь» на заданной глубине; размеры суммируются по вложенным файлам
list_awk='
function trim_first(s,    i) { for (i = 1; i <= 5; i++) sub(/^ *[^ ]+/, "", s); sub(/^ /, "", s); return s }
{
    t = substr($0, 1, 1)
    name = trim_first($0)
    if (t == "l") sub(/ -> .*$/, "", name)
    if (t == "h") sub(/ link to .*$/, "", name)
    size = ($3 ~ /^[0-9]+$/ && t == "-") ? $3 + 0 : 0
    sub(/^\.\//, "", name); sub(/\/$/, "", name)
    if (name == "" || name == ".") next
    n = split(name, p, "/")
    d = (n < D) ? n : D
    path = p[1]; for (i = 2; i <= d; i++) path = path "/" p[i]
    if (n > D || t == "d") kind[path] = "d"; else if (!(path in kind)) kind[path] = "f"
    sz[path] += size
}
END { for (k in kind) printf "%s\t%s\t%.0f\t%s\n", S, kind[k], sz[k], k }'

list_set() {
    local set=$1 sn out i; local -a st; sn="$(set_name "$set")"
    out="$(mktemp)"
    cat_set "$set" | dec_stage "$set" | zstd -d -T0 -q -c \
        | LC_ALL=C tar --list --verbose --quoting-style=literal --file=- \
        | LC_ALL=C awk -v D="$DEPTH" -v S="$sn" "$list_awk" >"$out"
    st=("${PIPESTATUS[@]}")
    for i in 0 1 2 3 4; do ((st[i] == 0)) || { rm -f "$out"; die "$sn: ошибка чтения архива (коды: ${st[*]})"; }; done
    LC_ALL=C sort -t "$(printf '\t')" -k4,4 "$out"
    rm -f "$out"
}

if ((LIST)); then
    for set in "${CAND[@]}"; do list_set "$set"; done
    exit 0
fi

if ((TEST)); then
    echo "[*] Режим --test: распаковки не будет"
else
    if ((SKIP_OLD)); then policy="существующие файлы пропускаются"; else policy="существующие файлы будут перезаписаны"; fi
    echo "[*] Распаковка в: $TARGET ($policy); sudo: $USE_SUDO"
    if ((ORIG && !YES)); then
        read -r -p "Распаковать поверх исходного пути $TARGET? [y/N] " a
        [[ $a == y || $a == Y || $a == д || $a == Д ]] || die "Отменено"
    fi
    "${pre[@]}" mkdir -p -- "$TARGET" || die "Не удалось создать $TARGET"
fi
((${#MEMBERS[@]})) && echo "[*] Выбранные элементы: ${MEMBERS[*]#./}"

stage_tar() {
    local -a extra=()
    ((SKIP_OLD)) && extra+=(--skip-old-files)
    if ((TEST)); then tar --list --file=- --no-wildcards --quoting-style=literal -- "$@" >/dev/null
    else "${pre[@]}" tar --extract --file=- --directory="$TARGET" --acls --xattrs --numeric-owner --preserve-permissions \
            --no-wildcards --quoting-style=literal "${extra[@]}" -- "$@"
    fi
}

declare -A TRIED=() MISSING=()
n=0
for set in "${CAND[@]}"; do
    n=$((n + 1))
    echo "[*] ($n/${#CAND[@]}) $(set_name "$set")"
    : >"$errf"
    cat_set "$set" | dec_stage "$set" | zstd -d -T0 -q -c | stage_tar "${MEMBERS[@]}" 2>"$errf"
    st=("${PIPESTATUS[@]}")
    for i in 0 1 2; do ((st[i] == 0)) || die "$(set_name "$set"): ошибка чтения/расшифровки (коды: ${st[*]})"; done
    real="$(grep -v -E 'Not found in archive|Exiting with failure status due to previous errors' "$errf")"
    if ((st[3] != 0)) && [[ -n $real ]]; then printf '%s\n' "$real" >&2; die "$(set_name "$set"): ошибка распаковки (tar код ${st[3]})"; fi
    [[ -n $real ]] && printf '%s\n' "$real" >&2
    for m in "${MEMBERS[@]}"; do
        TRIED[$m]=$(( ${TRIED[$m]:-0} + 1 ))
        grep -qxF "tar: $m: Not found in archive" "$errf" && MISSING[$m]=$(( ${MISSING[$m]:-0} + 1 ))
    done
done

bad=0
for m in "${MEMBERS[@]}"; do
    if (( ${TRIED[$m]:-0} == ${MISSING[$m]:-0} )); then echo "[ERR] В архивах нет элемента: ${m#./}" >&2; bad=1; fi
done
((bad)) && exit 1
echo "[OK] Готово: обработано архивов — $n${MEMBERS[*]:+, элементов — ${#MEMBERS[@]}}."
