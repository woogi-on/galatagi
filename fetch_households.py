#!/usr/bin/env python3
"""단지별 세대수 붙이기 (환금성 = 100세대당 1년 거래 수 계산용)

국토교통부 '공동주택 단지 목록제공 서비스'로 구·시마다 단지 목록(kaptCode)을 받고,
'공동주택 기본 정보제공 서비스'로 세대수를 받아 data/households.json에 모아 둔다.
이미 받은 단지는 다시 묻지 않고, 못 찾은 단지는 60일 뒤에 다시 시도한다.
끝나면 data/data.json의 각 단지에 "hh"(세대수)를 넣는다.

공공데이터포털에서 두 API를 활용신청하면 기존 DATA_GO_KR_KEY 그대로 쓸 수 있다.
API 주소가 바뀌어도 아래 후보를 차례로 시도하고, 성공한 주소를 households.json에 기억한다.
  python3 scripts/fetch_households.py --probe   # 어떤 주소가 되는지만 확인
"""
import argparse, datetime as dt, json, os, re, sys, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIST_URLS = [
    "https://apis.data.go.kr/1613000/AptListService3/getSigunguAptList3",
    "https://apis.data.go.kr/1613000/AptListServiceV3/getSigunguAptListV3",
    "https://apis.data.go.kr/1613000/AptListService2/getSigunguAptList2",
    "https://apis.data.go.kr/1611000/AptListService/getSigunguAptList",
]
INFO_URLS = [
    "https://apis.data.go.kr/1613000/AptBasisInfoServiceV5/getAphusBassInfoV5",
    "https://apis.data.go.kr/1613000/AptBasisInfoServiceV4/getAphusBassInfoV4",
    "https://apis.data.go.kr/1613000/AptBasisInfoServiceV3/getAphusBassInfoV3",
    "https://apis.data.go.kr/1613000/AptBasisInfoServiceV5/getAphusDtlInfoV5",
    "https://apis.data.go.kr/1611000/AptBasisInfoService/getAphusBassInfo",
]
RETRY_DAYS = 60
MAX_INFO_CALLS = 3000   # 하루 호출 한도(개발계정 1만 건) 안에서 넉넉히


def get(url, params, key):
    q = urllib.parse.urlencode(params)
    full = f"{url}?serviceKey={key}&{q}" if "%" in key else f"{url}?{urllib.parse.urlencode({'serviceKey': key})}&{q}"
    with urllib.request.urlopen(full, timeout=30) as r:
        return r.read()


def items_of(raw):
    """JSON이든 XML이든 item 목록(dict)으로"""
    txt = raw.decode("utf-8", "replace").strip()
    if txt.startswith("{"):
        j = json.loads(txt)
        body = j.get("response", j).get("body", j.get("body", {}))
        it = body.get("items", body.get("item", []))
        if isinstance(it, dict):
            it = it.get("item", it)
        if isinstance(it, dict):
            it = [it]
        return [x for x in (it or []) if isinstance(x, dict)], body.get("totalCount")
    root = ET.fromstring(raw)
    code = (root.findtext(".//resultCode") or "").strip()
    if code and code not in ("00", "000"):
        raise RuntimeError(f"{code} {root.findtext('.//resultMsg')}")
    out = [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]
    tc = root.findtext(".//totalCount")
    return out, int(tc) if tc and tc.isdigit() else None


def norm(s):
    s = re.sub(r"\(.*?\)|\[.*?\]", "", s or "")
    s = re.sub(r"아파트|APT|apt|\s|[·\-_.,]", "", s)
    s = s.replace("e편한세상", "이편한세상").replace("e-편한세상", "이편한세상")
    return s.lower()


def dong_of(it):
    for f in ("as4", "as3", "kaptAddr", "bjdName"):
        v = it.get(f) or ""
        m = re.search(r"([가-힣0-9]+[동가리])\b", v)
        if m:
            return m.group(1)
    return ""


def find_url(cands, params, key, cfg, name):
    if cfg.get(name):
        cands = [cfg[name]] + [u for u in cands if u != cfg[name]]
    errs = []
    for u in cands:
        try:
            its, _ = items_of(get(u, params, key))
            if its:
                cfg[name] = u
                return u, its
            errs.append(f"{u} → 빈 응답")
        except Exception as e:
            errs.append(f"{u} → {str(e)[:120]}")
        time.sleep(0.2)
    print("\n".join(errs), file=sys.stderr)
    return None, []


def list_complexes(url, gu, key):
    out, page = [], 1
    while True:
        its, total = items_of(get(url, {"sigunguCode": gu, "pageNo": page, "numOfRows": 1000, "_type": "json"}, key))
        out += its
        if not its or len(its) < 1000 or (total and len(out) >= total):
            return out
        page += 1
        time.sleep(0.15)


def hh_of(it):
    for f in ("kaptdaCnt", "hoCnt", "kaptDaCnt", "hshldCnt"):
        v = str(it.get(f) or "").replace(",", "").strip()
        if v.isdigit() and int(v) > 0:
            return int(v)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true", help="API 주소가 되는지만 확인")
    a = ap.parse_args()
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if not key:
        sys.exit("DATA_GO_KR_KEY 환경변수가 없습니다.")
    data_path, cache_path = ROOT / "data/data.json", ROOT / "data/households.json"
    data = json.loads(data_path.read_text(encoding="utf-8"))
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    cfg, hh, miss = cache.setdefault("_api", {}), cache.setdefault("hh", {}), cache.setdefault("miss", {})
    today = dt.date.today()

    def save():
        for c in data["complexes"]:
            if c["k"] in hh:
                c["hh"] = hh[c["k"]]
        data_path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        cache_path.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")

    by_gu = {}
    for c in data["complexes"]:
        if c["k"] in hh:
            continue
        m = miss.get(c["k"])
        if m and (today - dt.date.fromisoformat(m)).days < RETRY_DAYS:
            continue
        by_gu.setdefault(c["gu"], []).append(c)

    first_gu = next(iter(by_gu), next(iter(data.get("regions", {"11560": ""}))))
    lurl, sample = find_url(LIST_URLS, {"sigunguCode": first_gu, "pageNo": 1, "numOfRows": 5, "_type": "json"}, key, cfg, "list")
    if not lurl:
        save(); sys.exit("단지 목록 API에 연결하지 못했어요. 공공데이터포털에서 '국토교통부_공동주택 단지 목록제공 서비스'를 활용신청했는지 확인하세요. (이미 받은 세대수는 그대로 넣었어요)")
    print(f"단지 목록 API: {lurl} (예: {sample[0]})", file=sys.stderr)
    code0 = sample[0].get("kaptCode")
    iurl, isample = find_url(INFO_URLS, {"kaptCode": code0, "_type": "json"}, key, cfg, "info")
    if not iurl:
        save(); sys.exit("기본 정보 API에 연결하지 못했어요. '국토교통부_공동주택 기본 정보제공 서비스'를 활용신청했는지 확인하세요. (이미 받은 세대수는 그대로 넣었어요)")
    print(f"기본 정보 API: {iurl} (세대수 {hh_of(isample[0])}, 항목 {list(isample[0])[:12]})", file=sys.stderr)
    if a.probe:
        save(); return

    calls = 0
    for gu, cs in by_gu.items():
        try:
            lst = list_complexes(lurl, gu, key)
        except Exception as e:
            print(f"{gu}: 목록 실패 {e}", file=sys.stderr)
            continue
        idx = [(norm(x.get("kaptName")), dong_of(x), x.get("kaptCode")) for x in lst if x.get("kaptCode")]
        found = 0
        for c in cs:
            n, umd = norm(c["name"]), c["umd"]
            umd2 = re.sub(r"\d+가$", "", umd)
            best = None
            for kn, kd, code in idx:
                same_dong = not kd or kd == umd or kd.startswith(umd2)
                if kn == n and same_dong:
                    best = code; break
                if same_dong and len(n) >= 3 and len(kn) >= 3 and (n in kn or kn in n):
                    best = best or code
            if not best or calls >= MAX_INFO_CALLS:
                if not best:
                    miss[c["k"]] = today.isoformat()
                continue
            try:
                its, _ = items_of(get(iurl, {"kaptCode": best, "_type": "json"}, key)); calls += 1
                v = hh_of(its[0]) if its else None
                if v:
                    hh[c["k"]] = v; found += 1
                else:
                    miss[c["k"]] = today.isoformat()
            except Exception as e:
                print(f"  {c['name']}: {str(e)[:80]}", file=sys.stderr)
            time.sleep(0.12)
        print(f"{data['regions'].get(gu, gu)}: 새로 찾은 세대수 {found}/{len(cs)}", file=sys.stderr)

    save()
    print(f"완료: 세대수 있는 단지 {sum(1 for c in data['complexes'] if 'hh' in c)}/{len(data['complexes'])}곳 (이번 호출 {calls}건)", file=sys.stderr)


if __name__ == "__main__":
    main()
