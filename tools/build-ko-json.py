# -*- coding: utf-8 -*-
"""한국어 카드 이름·설명 번들(App/cards-ko.json.gz) 생성.

입력: EDOPro 한국어 cdb 들 (기본 D:\edopro\repositories\languages\**\*.cdb)
출력: { "<card id>": ["한국어 이름", "한국어 설명"], ... } gzip

우선순위: 공식 cards.cdb → 한국어-1 팩들 → 나머지(임시/구버전) — 먼저 읽은 값이 이긴다.
"""
import argparse, glob, gzip, json, os, sqlite3, sys

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--languages", default=r"D:\edopro\repositories\languages")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "App", "cards-ko.json.gz"))
    args = ap.parse_args()
    base = args.languages
    order = []
    for rel in ("한국어\\cards.cdb", "한국어\\cards-rush.cdb", "한국어\\cards-unofficial.cdb",
                "한국어\\cards-skills.cdb", "한국어\\cards-skills-unofficial.cdb",
                "한국어\\goat-entries.cdb"):
        p = os.path.join(base, rel)
        if os.path.exists(p):
            order.append(p)
    order += sorted(glob.glob(os.path.join(base, "한국어-1", "*.cdb")))
    order += sorted(glob.glob(os.path.join(base, "한국어-2", "*.cdb")))
    for rel in ("한국어-3\\korean_temp.cdb", "한국어-3\\over_test.cdb"):
        p = os.path.join(base, rel)
        if os.path.exists(p):
            order.append(p)
    ko = {}
    for p in order:
        try:
            con = sqlite3.connect(p)
            for cid, name, desc in con.execute("select id,name,desc from texts"):
                if not name:
                    continue
                if cid in ko:
                    continue
                ko[cid] = [name.strip(), (desc or "").replace("\r\n", "\n")]
        except Exception as e:  # noqa: BLE001
            print("skip", p, e, file=sys.stderr)
    blob = json.dumps({str(k): v for k, v in sorted(ko.items())}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    out = os.path.abspath(args.out)
    with open(out, "wb") as f:
        f.write(gzip.compress(blob, 9, mtime=0))
    print("cards-ko:", len(ko), "raw KB", len(blob) // 1024, "->", out)

if __name__ == "__main__":
    main()
