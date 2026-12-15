# -*- coding: utf-8 -*-
"""cdb(카드 DB) 조회 + **저장소 갱신 후 카드 반영 여부 확인**.

용도: `databases` 리포를 갱신한 뒤 "이 카드가 실제로 cdb 에 들어왔나 / 값이 바뀌었나" 를 확인한다.

  - 검색: `/api/cards?q=&kind=&sub=&attr=&race=&level=&atk_min=&atk_max=&def_min=&def_max=&group=&sort=&offset=&limit=`
    카드 ID · 영어/한국어 이름 · 효과 문구, 분류/속성/종족/레벨/ATK·DEF 범위/출처 필터, 정렬, 페이지
    결과에 **출처 cdb 파일 + 그 파일의 mtime** 을 함께 준다(= 언제 갱신됐는지)
  - 상세: `/api/cards/<id>` — datas + texts(str1~16) + 한국어 이름/설명 + 펜듈럼 스케일·링크 마커
  - 변경 감지: 스냅샷(기준) 대비 추가/변경/삭제. `/api/sync` 성공 후 **자동**으로 스냅샷을 갱신한다.
      `POST /api/cards/snapshot` 으로 수동 갱신도 가능.

한국어 이름/설명은 `App/cards-ko.json.gz` (`{id: [name, desc]}`) 에서 합친다
(없으면 영어만 표시. `MR_CARDS_KO` 로 경로를 바꿀 수 있다).
"""

import glob
import gzip
import hashlib
import io
import json
import os
import sqlite3
import threading
import time

ATTR = {
    0x01: "땅",
    0x02: "물",
    0x04: "화염",
    0x08: "바람",
    0x10: "빛",
    0x20: "어둠",
    0x40: "신",
}
# ocgcore oCGAPI_CONSTANTS.h 의 RACE_* (2026 기준, 64비트 값 포함)
RACE = {
    0x1: "전사족",
    0x2: "마법사족",
    0x4: "천사족",
    0x8: "악마족",
    0x10: "언데드족",
    0x20: "기계족",
    0x40: "물족",
    0x80: "화염족",
    0x100: "암석족",
    0x200: "비행야수족",
    0x400: "식물족",
    0x800: "곤충족",
    0x1000: "번개족",
    0x2000: "드래곤족",
    0x4000: "야수족",
    0x8000: "야수전사족",
    0x10000: "공룡족",
    0x20000: "어류족",
    0x40000: "해룡족",
    0x80000: "파충류족",
    0x100000: "사이킥족",
    0x200000: "환신야수족",
    0x400000: "창조신족",
    0x800000: "환룡족",
    0x1000000: "사이버스족",
    0x2000000: "환상마족",
    0x4000000: "사이보그족",
    0x8000000: "마도기사족",
    0x10000000: "하이드래곤족",
    0x20000000: "오메가사이킥족",
    0x40000000: "천계전사족",
    0x80000000: "갤럭시족",
    0x4000000000000000: "요괴족",
}

TYPE_MONSTER = 0x1
TYPE_SPELL = 0x2
TYPE_TRAP = 0x4
TYPE_NORMAL = 0x10
TYPE_EFFECT = 0x20
TYPE_FUSION = 0x40
TYPE_RITUAL = 0x80
TYPE_SPIRIT = 0x200
TYPE_UNION = 0x400
TYPE_GEMINI = 0x800
TYPE_TUNER = 0x1000
TYPE_SYNCHRO = 0x2000
TYPE_TOKEN = 0x4000
TYPE_MAXIMUM = 0x8000
TYPE_QUICKPLAY = 0x10000
TYPE_CONTINUOUS = 0x20000
TYPE_EQUIP = 0x40000
TYPE_FIELD = 0x80000
TYPE_COUNTER = 0x100000
TYPE_FLIP = 0x200000
TYPE_TOON = 0x400000
TYPE_XYZ = 0x800000
TYPE_PENDULUM = 0x1000000
TYPE_SPSUMMON = 0x2000000
TYPE_LINK = 0x4000000

# `/api/cards?sub=` 키 → 타입 비트
SUB_BITS = {
    "normal": TYPE_NORMAL,
    "effect": TYPE_EFFECT,
    "fusion": TYPE_FUSION,
    "ritual": TYPE_RITUAL,
    "spirit": TYPE_SPIRIT,
    "union": TYPE_UNION,
    "gemini": TYPE_GEMINI,
    "tuner": TYPE_TUNER,
    "synchro": TYPE_SYNCHRO,
    "token": TYPE_TOKEN,
    "maximum": TYPE_MAXIMUM,
    "quickplay": TYPE_QUICKPLAY,
    "continuous": TYPE_CONTINUOUS,
    "equip": TYPE_EQUIP,
    "field": TYPE_FIELD,
    "counter": TYPE_COUNTER,
    "flip": TYPE_FLIP,
    "toon": TYPE_TOON,
    "xyz": TYPE_XYZ,
    "pendulum": TYPE_PENDULUM,
    "spsummon": TYPE_SPSUMMON,
    "link": TYPE_LINK,
}
SUB_LABELS = [
    ("normal", "일반 몬스터"),
    ("effect", "효과 몬스터"),
    ("ritual", "의식 몬스터"),
    ("fusion", "융합 몬스터"),
    ("synchro", "싱크로 몬스터"),
    ("xyz", "엑시즈 몬스터"),
    ("link", "링크 몬스터"),
    ("pendulum", "펜듈럼"),
    ("tuner", "튜너"),
    ("token", "토큰"),
    ("flip", "리버스"),
    ("toon", "툰"),
    ("spirit", "스피릿"),
    ("union", "유니온"),
    ("gemini", "듀얼"),
    ("maximum", "맥시멈"),
    ("quickplay", "속공 마법"),
    ("continuous", "지속"),
    ("equip", "장착 마법"),
    ("field", "필드 마법"),
    ("counter", "카운터 함정"),
]

MONSTER_MODS = [
    (TYPE_PENDULUM, "펜듈럼"),
    (TYPE_TUNER, "튜너"),
    (TYPE_FLIP, "리버스"),
    (TYPE_TOON, "툰"),
    (TYPE_SPIRIT, "스피릿"),
    (TYPE_UNION, "유니온"),
    (TYPE_GEMINI, "듀얼"),
    (TYPE_MAXIMUM, "맥시멈"),
    (TYPE_TOKEN, "토큰"),
    (TYPE_SPSUMMON, "특수 소환"),
]

# link_marker 비트 (ocgapi_constants.h 는 8진 표기: 0001/0002/0004/0010/0040/0100/0200/0400)
LINK_MARKERS = [
    (0o001, "↙"),
    (0o002, "↓"),
    (0o004, "↘"),
    (0o010, "←"),
    (0o040, "→"),
    (0o100, "↖"),
    (0o200, "↑"),
    (0o400, "↗"),
]

GROUPS = [
    ("", "전체 출처"),
    ("official", "공식"),
    ("prerelease", "프리릴리즈"),
    ("unofficial", "비공식"),
    ("rush", "러시"),
    ("skill", "스킬"),
    ("other", "기타"),
]


def group_of(src):
    name = (src or "").lower()
    if name == "cards.cdb" or name.startswith("release-"):
        return "official"
    if name.startswith("prerelease-"):
        return "rush" if "rush" in name else "prerelease"
    if "rush" in name:
        return "rush"
    if name.startswith("cards-skills"):
        return "skill"
    if "unofficial" in name:
        return "unofficial"
    return "other"


def kind_text(ctype):
    """카드 종류를 한국어로. (몬스터/마법/함정 + 세부 종류)"""
    if ctype is None:
        return "?"
    if ctype & TYPE_TRAP:
        tags = []
        if ctype & TYPE_CONTINUOUS:
            tags.append("지속")
        if ctype & TYPE_COUNTER:
            tags.append("카운터")
        return (" ".join(tags) + " 함정").strip() if tags else "일반 함정"
    if ctype & TYPE_SPELL:
        tags = []
        if ctype & TYPE_QUICKPLAY:
            tags.append("속공")
        if ctype & TYPE_CONTINUOUS:
            tags.append("지속")
        if ctype & TYPE_EQUIP:
            tags.append("장착")
        if ctype & TYPE_FIELD:
            tags.append("필드")
        if ctype & TYPE_COUNTER:
            tags.append("카운터")
        if ctype & TYPE_RITUAL:
            tags.append("의식")
        return (" ".join(tags) + " 마법").strip() if tags else "일반 마법"
    if ctype & TYPE_MONSTER:
        if ctype & TYPE_LINK:
            base = "링크"
        elif ctype & TYPE_XYZ:
            base = "엑시즈"
        elif ctype & TYPE_SYNCHRO:
            base = "싱크로"
        elif ctype & TYPE_FUSION:
            base = "융합"
        elif ctype & TYPE_RITUAL:
            base = "의식"
        elif ctype & TYPE_NORMAL:
            base = "일반"
        elif ctype & TYPE_EFFECT:
            base = "효과"
        else:
            base = ""
        text = (base + " 몬스터").strip()
        mods = [label for bit, label in MONSTER_MODS if ctype & bit]
        if mods:
            text += " · " + " · ".join(mods)
        return text
    return "?"


def _level_parts(raw):
    """cdb level 필드 분해 — data_manager.cpp: level & 0xff, lscale=(>>24), rscale=(>>16)."""
    raw = int(raw or 0)
    level = -(raw & 0xFF) if raw < 0 else (raw & 0xFF)
    return level, (raw >> 24) & 0xFF, (raw >> 16) & 0xFF


def _markers(defense):
    try:
        bits = int(defense or 0)
    except (TypeError, ValueError):
        bits = 0
    return "".join(ch for bit, ch in LINK_MARKERS if bits & bit)


def _int_or_none(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text, 0)
    except ValueError:
        try:
            return int(text)
        except ValueError:
            return None


def _desc_hash(text):
    return hashlib.sha1((text or "").encode("utf-8", "replace")).hexdigest()[:12]


class CardIndex(object):
    def __init__(self, st, ko_path=None):
        self.st = st
        base = getattr(st, "base", "/multirole")
        self.dir = os.environ.get("MR_CDB_DIR") or os.path.join(
            base, "sync", "databases"
        )
        persist = os.path.dirname(getattr(st, "auth_path", "") or ".") or "."
        self.cache_dir = os.environ.get("MR_CARD_CACHE_DIR") or os.path.join(
            persist, "_cache"
        )
        self.snap_path = os.path.join(self.cache_dir, "cdb-snapshot.json")
        self.diff_path = os.path.join(self.cache_dir, "cdb-changes.json")
        self.ko_path = (
            ko_path
            or os.environ.get("MR_CARDS_KO")
            or os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "cards-ko.json.gz"
            )
        )
        self._lock = threading.Lock()
        self._cards = {}
        self._meta = []
        self._loaded_at = 0.0
        self._stamp = None
        self._ko = None
        self._fileinfo = {}

    # -- 파일 -------------------------------------------------------------- #
    def files(self):
        cards = self._cards
        counts = {}
        if cards:
            for rec in cards.values():
                src = rec.get("src") or ""
                counts[src] = counts.get(src, 0) + 1
        out = []
        for full in sorted(glob.glob(os.path.join(self.dir, "*.cdb"))):
            name = os.path.basename(full)
            try:
                stt = os.stat(full)
            except OSError:
                continue
            item = {
                "name": name,
                "bytes": stt.st_size,
                "mtime": time.strftime(
                    "%Y-%m-%d %H:%M:%S", time.localtime(stt.st_mtime)
                ),
                "group": group_of(name),
            }
            if counts:
                item["count"] = counts.get(name, 0)
            out.append(item)
        return out

    def _stamp_now(self):
        parts = []
        for full in sorted(glob.glob(os.path.join(self.dir, "*.cdb"))):
            try:
                stt = os.stat(full)
            except OSError:
                continue
            parts.append(
                "%s:%d:%d" % (os.path.basename(full), stt.st_size, int(stt.st_mtime))
            )
        return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()

    # -- 한국어 이름/설명 --------------------------------------------------- #
    def _load_ko(self):
        if self._ko is not None:
            return self._ko
        data = {}
        try:
            with gzip.open(self.ko_path, "rt", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for key, val in raw.items():
                    try:
                        cid = int(key)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(val, (list, tuple)) and val:
                        data[cid] = (
                            str(val[0] or ""),
                            str(val[1] if len(val) > 1 else ""),
                        )
        except (OSError, ValueError, EOFError):
            data = {}
        self._ko = data
        return data

    # -- 로드 -------------------------------------------------------------- #
    def _read_cdb(self, path):
        rows = {}
        try:
            con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
        except sqlite3.Error:
            return rows
        try:
            datas = {}
            for row in con.execute(
                "select id,ot,alias,setcode,type,atk,def,level,race,attribute from datas"
            ):
                datas[row[0]] = row
            try:
                text_cols = [r[1] for r in con.execute("PRAGMA table_info(texts)")]
            except sqlite3.Error:
                text_cols = ["id", "name", "desc"] + ["str%d" % i for i in range(1, 6)]
            str_cols = [c for c in text_cols if c.startswith("str") and c[3:].isdigit()]
            str_cols.sort(key=lambda c: int(c[3:]))
            select = (
                "select id,name,desc"
                + "".join("," + c for c in str_cols)
                + " from texts"
            )
            for row in con.execute(select):
                d = datas.get(row[0])
                if not d:
                    continue
                rec = {
                    "id": d[0],
                    "ot": d[1],
                    "alias": d[2],
                    "setcode": d[3],
                    "type": d[4],
                    "atk": d[5],
                    "def": d[6],
                    "level": d[7],
                    "race": d[8],
                    "attribute": d[9],
                    "name": row[1] or "",
                    "desc": row[2] or "",
                }
                for i, col in enumerate(str_cols):
                    rec[col] = row[3 + i] or ""
                rows[row[0]] = rec
        except sqlite3.Error:
            pass
        finally:
            try:
                con.close()
            except sqlite3.Error:
                pass
        return rows

    def ensure(self, force=False):
        stamp = self._stamp_now()
        with self._lock:
            if not force and self._cards and stamp == self._stamp:
                return self._cards
            ko = self._load_ko()
            cards = {}
            for full in sorted(glob.glob(os.path.join(self.dir, "*.cdb"))):
                name = os.path.basename(full)
                rows = self._read_cdb(full)
                for cid, rec in rows.items():
                    rec["src"] = name
                    rec["group"] = group_of(name)
                    name_ko, desc_ko = ko.get(cid, ("", ""))
                    rec["name_ko"] = name_ko
                    rec["desc_ko"] = desc_ko
                    rec["_nl"] = (rec["name"] or "").lower()
                    rec["_nkl"] = (name_ko or "").lower()
                    rec["_dl"] = (rec["desc"] or "").lower()
                    rec["_dkl"] = (desc_ko or "").lower()
                    cards[cid] = rec
            self._cards = cards
            self._stamp = stamp
            self._loaded_at = time.time()
            self._fileinfo = {}
            return cards

    # -- 내부: 파생 필드 ---------------------------------------------------- #
    def _derive(self, rec):
        ctype = rec.get("type") or 0
        level, lscale, rscale = _level_parts(rec.get("level"))
        is_link = bool(ctype & TYPE_LINK)
        is_xyz = bool(ctype & TYPE_XYZ)
        is_pend = bool(ctype & TYPE_PENDULUM)
        return {
            "kind": kind_text(ctype),
            "kind_group": (
                "monster"
                if ctype & TYPE_MONSTER
                else "spell"
                if ctype & TYPE_SPELL
                else "trap"
                if ctype & TYPE_TRAP
                else "other"
            ),
            "attr": ATTR.get(rec.get("attribute"), ""),
            "attr_code": rec.get("attribute"),
            "race": RACE.get(rec.get("race"), ""),
            "race_code": rec.get("race"),
            "level": level,
            "level_mode": ("link" if is_link else "rank" if is_xyz else "level"),
            "lscale": lscale if is_pend else None,
            "rscale": rscale if is_pend else None,
            "markers": _markers(rec.get("def")) if is_link else "",
        }

    def _slim(self, rec):
        out = {
            "id": rec["id"],
            "name": rec["name"],
            "name_ko": rec.get("name_ko") or "",
        }
        out.update(self._derive(rec))
        out.update(
            {
                "type": rec.get("type"),
                "atk": rec.get("atk"),
                "def": rec.get("def"),
                "src": rec.get("src"),
                "group": rec.get("group"),
                "mtime": (self._fileinfo.get(rec.get("src")) or {}).get("mtime"),
            }
        )
        return out

    # -- 검색 -------------------------------------------------------------- #
    def _matches(
        self,
        rec,
        kind,
        sub_bit,
        attr_code,
        race_code,
        level_value,
        atk_min,
        atk_max,
        def_min,
        def_max,
        group,
        terms,
    ):
        ctype = rec.get("type") or 0
        if kind == "monster" and not ctype & TYPE_MONSTER:
            return False
        if kind == "spell" and not ctype & TYPE_SPELL:
            return False
        if kind == "trap" and not ctype & TYPE_TRAP:
            return False
        if sub_bit is not None and not (ctype & sub_bit):
            return False
        if attr_code is not None and rec.get("attribute") != attr_code:
            return False
        if race_code is not None and rec.get("race") != race_code:
            return False
        if level_value is not None:
            lv, _ls, _rs = _level_parts(rec.get("level"))
            if lv != level_value:
                return False
        atk = rec.get("atk")
        defense = rec.get("def")
        is_link = bool(ctype & TYPE_LINK)
        if atk_min is not None or atk_max is not None:
            if atk is None or atk < 0:
                return False
            if atk_min is not None and atk < atk_min:
                return False
            if atk_max is not None and atk > atk_max:
                return False
        if def_min is not None or def_max is not None:
            if is_link or defense is None or defense < 0:
                return False
            if def_min is not None and defense < def_min:
                return False
            if def_max is not None and defense > def_max:
                return False
        if group and rec.get("group") != group:
            return False
        if terms:
            nl = rec.get("_nl", "")
            nkl = rec.get("_nkl", "")
            dl = rec.get("_dl", "")
            dkl = rec.get("_dkl", "")
            sid = str(rec.get("id"))
            for term in terms:
                if (
                    term not in nl
                    and term not in nkl
                    and term not in dl
                    and term not in dkl
                    and term not in sid
                ):
                    return False
        return True

    def query(
        self,
        q="",
        limit=50,
        offset=0,
        kind="",
        sub="",
        attr="",
        race="",
        level="",
        atk_min=None,
        atk_max=None,
        def_min=None,
        def_max=None,
        group="",
        sort="relevance",
    ):
        cards = self.ensure()
        if not self._fileinfo:
            self._fileinfo = {f["name"]: f for f in self.files()}
        q = (q or "").strip()
        ql = q.lower()
        terms = ql.split() if ql else []
        kind = (kind or "").strip().lower()
        sub = (sub or "").strip().lower()
        sub_bit = SUB_BITS.get(sub)
        attr_code = _int_or_none(attr)
        race_code = _int_or_none(race)
        level_value = _int_or_none(level)
        atk_min = _int_or_none(atk_min)
        atk_max = _int_or_none(atk_max)
        def_min = _int_or_none(def_min)
        def_max = _int_or_none(def_max)
        group = (group or "").strip().lower()
        sort = (sort or "relevance").strip().lower()
        try:
            limit = max(1, min(int(limit), 200))
        except (TypeError, ValueError):
            limit = 50
        try:
            offset = max(0, int(offset))
        except (TypeError, ValueError):
            offset = 0

        matched = []
        for cid, rec in cards.items():
            if self._matches(
                rec,
                kind,
                sub_bit,
                attr_code,
                race_code,
                level_value,
                atk_min,
                atk_max,
                def_min,
                def_max,
                group,
                terms,
            ):
                matched.append(rec)
        total = len(matched)

        def name_key(rec):
            return (rec.get("name_ko") or rec.get("name") or "").lower()

        def score(rec):
            if not ql:
                return 0
            sid = str(rec["id"])
            nl = rec.get("_nl", "")
            nkl = rec.get("_nkl", "")
            if ql == sid or ql == nl or ql == nkl:
                return 0
            if nl.startswith(ql) or nkl.startswith(ql):
                return 1
            if ql in nl or ql in nkl:
                return 2
            for term in terms:
                if term in nl or term in nkl:
                    return 2
            return 3

        if sort == "id":
            matched.sort(key=lambda r: r["id"])
        elif sort == "atk":
            matched.sort(key=lambda r: (-(r.get("atk") or 0), r["id"]))
        elif sort == "def":
            matched.sort(key=lambda r: (-(r.get("def") or 0), r["id"]))
        elif sort == "level":
            matched.sort(key=lambda r: (-_level_parts(r.get("level"))[0], r["id"]))
        elif sort == "name":
            matched.sort(key=name_key)
        elif ql:
            matched.sort(key=lambda r: (score(r), r["id"]))
        else:
            matched.sort(key=name_key)
        items = [self._slim(rec) for rec in matched[offset : offset + limit]]
        return {"items": items, "total": total, "offset": offset, "limit": limit}

    def search(self, q="", limit=50):
        """호환용(이전 시그니처): q 로 검색한 요약 목록."""
        return self.query(q=q, limit=limit)["items"]

    def meta(self):
        cards = self.ensure()
        groups = []
        for key, label in GROUPS:
            count = (
                len(cards)
                if not key
                else sum(1 for r in cards.values() if r.get("group") == key)
            )
            groups.append({"key": key, "label": label, "count": count})
        return {
            "total": len(cards),
            "attrs": [{"code": c, "label": l} for c, l in sorted(ATTR.items())],
            "races": [{"code": c, "label": l} for c, l in sorted(RACE.items())],
            "subs": [{"key": k, "label": l} for k, l in SUB_LABELS],
            "groups": groups,
            "ko": bool(self._load_ko()),
            "files": self.files(),
        }

    def get(self, cid):
        cards = self.ensure()
        rec = cards.get(int(cid))
        if not rec:
            return None
        out = {k: v for k, v in rec.items() if not k.startswith("_")}
        out.update(self._derive(rec))
        out["cdb"] = self._file_info(rec.get("src"))
        return out

    def _file_info(self, name):
        if not name:
            return None
        full = os.path.join(self.dir, name)
        try:
            stt = os.stat(full)
        except OSError:
            return {"name": name}
        return {
            "name": name,
            "bytes": stt.st_size,
            "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stt.st_mtime)),
        }

    # -- 스냅샷 / 변경 ------------------------------------------------------ #
    def _current_state(self):
        cards = self.ensure(force=True)
        state = {}
        for cid, rec in cards.items():
            state[str(cid)] = [
                rec["name"],
                rec["type"],
                rec["atk"],
                rec["def"],
                rec["level"],
                _desc_hash(rec.get("desc")),
            ]
        return state

    def snapshot(self, why="manual"):
        """현재 상태를 기준으로 저장하고, 직전 스냅샷과 비교한 결과를 남긴다."""
        now = self._current_state()
        prev = {}
        try:
            with io.open(self.snap_path, "r", encoding="utf-8") as f:
                prev = (json.load(f) or {}).get("cards") or {}
        except (OSError, ValueError):
            prev = {}

        added, changed, removed = [], [], []
        if prev:
            for cid, cur in now.items():
                old = prev.get(cid)
                if old is None:
                    added.append(cid)
                elif old != cur:
                    fields = []
                    for i, label in enumerate(
                        ("이름", "타입", "ATK", "DEF", "레벨", "설명")
                    ):
                        if (old[i] if i < len(old) else None) != cur[i]:
                            fields.append(label)
                    changed.append({"id": int(cid), "name": cur[0], "fields": fields})
            for cid in prev:
                if cid not in now:
                    removed.append(int(cid))

        name_of = {}
        cards = self.ensure()
        for cid in added:
            name_of[cid] = (cards.get(int(cid)) or {}).get("name", "")

        result = {
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "why": why,
            "first": not bool(prev),
            "counts": {
                "added": len(added),
                "changed": len(changed),
                "removed": len(removed),
                "total": len(now),
            },
            "added": [{"id": int(c), "name": name_of.get(c, "")} for c in added[:100]],
            "changed": changed[:100],
            "removed": removed[:100],
            "files": self.files(),
        }
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            tmp = self.snap_path + ".tmp"
            with io.open(tmp, "w", encoding="utf-8") as f:
                json.dump(
                    {"at": result["at"], "why": why, "cards": now},
                    f,
                    ensure_ascii=False,
                )
            os.replace(tmp, self.snap_path)
            tmp2 = self.diff_path + ".tmp"
            with io.open(tmp2, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False)
            os.replace(tmp2, self.diff_path)
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "result": result}

    def changes(self):
        out = {
            "counts": None,
            "at": None,
            "files": self.files(),
            "loaded": len(self._cards),
        }
        try:
            with io.open(self.diff_path, "r", encoding="utf-8") as f:
                out.update(json.load(f) or {})
        except (OSError, ValueError):
            pass
        return out
