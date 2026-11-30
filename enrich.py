#!/usr/bin/env python3
"""단지 정보 붙이기: 세대수·입주(사용승인)·동수·용적률·건폐율·전세가

fetch_trades.py가 만든 data/data.json에 아래 정보를 더한다. (모두 같은 DATA_GO_KR_KEY 사용)
  1) 건축물대장(국토교통부_건축HUB_건축물대장정보 서비스): 용적률·건폐율·세대수·사용승인일
  2) 공동주택 단지 목록 + 기본 정보(국토교통부_공동주택 ...): 세대수·사용승인일·동수 (1번에서 못 찾은 단지 보충)
  3) 아파트 전월세 실거래(국토교통부_아파트 전월세 실거래가 자료): 최근 6개월 전세 보증금 중앙값
1·2는 data/complex_info.json에 모아 두고 다시 묻지 않는다(못 찾은 단지는 60일 뒤 재시도).
API 하나가 안 돼도 나머지는 계속하고, 받아 둔 정보는 항상 data.json에 넣는다.
  python3 scripts/enrich.py --probe     # 각 API가 되는지만 확인
  python3 scripts/enrich.py --skip-rent # 전세는 건너뛰기
"""
import argparse, datetime as dt, json, os, re, statistics, sys, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BLD_RECAP = ["https://apis.data.go.kr/1613000/BldRgstHubService/getBrRecapTitleInfo",
             "https://apis.data.go.kr/1613000/BldRgstService_v2/getBrRecapTitleInfo"]
BLD_TITLE = ["https://apis.data.go.kr/1613000/BldRgstHubService/getBrTitleInfo",
             "https://apis.data.go.kr/1613000/BldRgstService_v2/getBrTitleInfo"]
APT_LIST = ["https://apis.data.go.kr/1613000/AptListService4/getSigunguAptList4",
            "https://apis.data.go.kr/1613000/AptListService3/getSigunguAptList3",
            "https://apis.data.go.kr/1613000/AptListServiceV3/getSigunguAptListV3",
            "https://apis.data.go.kr/1613000/AptListService2/getSigunguAptList2",
            "https://apis.data.go.kr/1611000/AptListService/getSigunguAptList"]
APT_INFO = ["https://apis.data.go.kr/1613000/AptBasisInfoServiceV5/getAphusBassInfoV5",
            "https://apis.data.go.kr/1613000/AptBasisInfoService4/getAphusBassInfo4",
            "https://apis.data.go.kr/1613000/AptBasisInfoServiceV4/getAphusBassInfoV4",
            "https://apis.data.go.kr/1613000/AptBasisInfoServiceV3/getAphusBassInfoV3",
            "https://apis.data.go.kr/1613000/AptBasisInfoServiceV5/getAphusDtlInfoV5",
            "https://apis.data.go.kr/1611000/AptBasisInfoService/getAphusBassInfo"]
RENT = ["https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent"]
RETRY_DAYS = 60
MAX_CALLS = 6000          # 한 번 돌 때 단지 정보 호출 상한 (API별 하루 1만 건 한도 안)
RENT_MONTHS = 6


def get(url, params, key):
    ks = f"serviceKey={key}" if "%" in key else urllib.parse.urlencode({"serviceKey": key})
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(f"{url}?{ks}&{urllib.parse.urlencode(params)}", timeout=40) as r:
                return r.read()
        except urllib.error.HTTPError:
            raise
        except Exception as e:     # 공공데이터포털 접속 지연(handshake timeout 등)은 잠깐 쉬고 다시
            last = e
            time.sleep(2 * (attempt + 1))
    raise last


def items_of(raw):
    txt = raw.decode("utf-8", "replace").strip()
    if txt.startswith("{"):
        j = json.loads(txt)
        resp = j.get("response", j)
        hd = resp.get("header", {})
        if hd.get("resultCode") not in (None, "00", "000"):
            raise RuntimeError(f"{hd.get('resultCode')} {hd.get('resultMsg')}")
        body = resp.get("body", {}) or {}
        it = body.get("items", body.get("item", []))
        if isinstance(it, dict):
            it = it.get("item", it)
        if isinstance(it, dict):
            it = [it]
        tc = body.get("totalCount")
        return [x for x in (it or []) if isinstance(x, dict)], int(tc) if str(tc).isdigit() else None
    root = ET.fromstring(raw)
    code = (root.findtext(".//resultCode") or "").strip()
    if code and code not in ("00", "000"):
        raise RuntimeError(f"{code} {root.findtext('.//resultMsg')}")
    if root.tag != "response" and root.find(".//returnAuthMsg") is not None:
        raise RuntimeError(root.findtext(".//returnAuthMsg"))
    out = [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]
    tc = root.findtext(".//totalCount")
    return out, int(tc) if tc and tc.isdigit() else None


def call(cands, params, key, cfg, name):
    """성공한 주소를 기억하며 후보 주소를 차례로 시도"""
    if cfg.get(name + "_plain") and "_type" in params:
        params = {k: v for k, v in params.items() if k != "_type"}
        if "numOfRows" in params:
            params["numOfRows"] = min(int(params["numOfRows"]), 100)
    order = ([cfg[name]] if cfg.get(name) else []) + [u for u in cands if u != cfg.get(name)]
    last = None
    for u in order:
        try:
            its, tc = items_of(get(u, params, key))
            cfg[name] = u
            return its, tc
        except urllib.error.HTTPError as e:
            last = f"{u} → HTTP {e.code}"
            if e.code == 400 and "_type" in params:
                try:
                    p2 = {k: v for k, v in params.items() if k != "_type"}
                    if "numOfRows" in p2:
                        p2["numOfRows"] = min(int(p2["numOfRows"]), 100)
                    its, tc = items_of(get(u, p2, key))
                    cfg[name] = u; cfg[name + "_plain"] = True
                    return its, tc
                except Exception as e2:
                    last = f"{u} → {str(e2)[:120]}"
            if e.code not in (400, 404, 500, 502):
                break
        except Exception as e:
            last = f"{u} → {str(e)[:120]}"
            if "NOT_REGISTERED" in str(e) or "ACCESS_DENIED" in str(e) or "30 " in str(e)[:3]:
                continue
    raise RuntimeError(last or "실패")


def num(v):
    v = str(v or "").replace(",", "").strip()
    try:
        return float(v)
    except ValueError:
        return None


def ym_of(v):
    v = re.sub(r"\D", "", str(v or ""))
    return f"{v[:4]}-{v[4:6]}" if len(v) >= 6 and v[:4] > "1900" else None


def norm(s):
    s = re.sub(r"\(.*?\)|\[.*?\]", "", s or "")
    s = re.sub(r"아파트|APT|apt|\s|[·\-_.,]", "", s)
    return s.replace("e편한세상", "이편한세상").lower()


# ---------- 1) 건축물대장 ----------
def lot_from(c, dmap):
    """건축물대장 지번: 실거래에 법정동코드가 있으면 그대로, 없으면 동 이름→코드 표 + 지번"""
    if c.get("j"):
        return c["j"]
    jb, umd = c.get("jb") or "", dmap.get(c["umd"])
    m = re.match(r"\s*(?:산\s*)?(\d+)(?:-(\d+))?", jb)
    if not (umd and m):
        return None
    return [c["gu"], umd, m.group(1).zfill(4), (m.group(2) or "0").zfill(4)]


def building(lot, key, cfg):
    sgg, umd, bun, ji = lot
    p = {"sigunguCd": sgg, "bjdongCd": umd, "platGbCd": "0", "bun": bun, "ji": ji, "numOfRows": 100, "pageNo": 1, "_type": "json"}
    its, _ = call(BLD_RECAP, p, key, cfg, "recap")
    if its:
        it = max(its, key=lambda x: num(x.get("totArea")) or 0)
        return {"far": num(it.get("vlRat")), "bcr": num(it.get("bcRat")), "hh": int(num(it.get("hhldCnt")) or 0) or None,
                "ud": ym_of(it.get("useAprDay")), "dc": int(num(it.get("mainBldCnt")) or 0) or None}
    its, _ = call(BLD_TITLE, p, key, cfg, "title")
    apt = [x for x in its if "아파트" in (x.get("mainPurpsCdNm") or "") or "공동주택" in (x.get("mainPurpsCdNm") or "")] or its
    if not apt:
        return None
    hh = sum(int(num(x.get("hhldCnt")) or 0) for x in apt) or None
    far = [num(x.get("vlRat")) for x in apt if num(x.get("vlRat"))]
    bcr = [num(x.get("bcRat")) for x in apt if num(x.get("bcRat"))]
    uds = sorted(filter(None, (ym_of(x.get("useAprDay")) for x in apt)))
    return {"far": max(far) if far else None, "bcr": max(bcr) if bcr else None, "hh": hh, "ud": uds[0] if uds else None, "dc": len(apt)}


# ---------- 2) 공동주택 기본정보 ----------
def kapt_index(gu, key, cfg):
    out, page = [], 1
    while True:
        its, tc = call(APT_LIST, {"sigunguCode": gu, "pageNo": page, "numOfRows": 1000, "_type": "json"}, key, cfg, "list")
        out += its
        if not its or (tc and len(out) >= tc) or (not tc and len(its) < 100):
            break
        page += 1
    idx, dmap = [], {}
    for x in out:
        dong = ""
        for f in ("as4", "as3", "kaptAddr"):
            m = re.search(r"([가-힣0-9]+[동가리])(?:\s|$)", x.get(f) or "")
            if m:
                dong = m.group(1); break
        bjd = re.sub(r"\D", "", str(x.get("bjdCode") or ""))
        if dong and len(bjd) == 10:
            dmap.setdefault(dong, bjd[5:])
        if x.get("kaptCode"):
            idx.append((norm(x.get("kaptName")), dong, x["kaptCode"]))
    return idx, dmap


def kapt_match(c, idx):
    n, umd = norm(c["name"]), c["umd"]
    umd2 = re.sub(r"\d+가$", "", umd)
    best = None
    for kn, kd, code in idx:
        same = not kd or kd == umd or kd.startswith(umd2)
        if same and kn == n:
            return code
        if same and len(n) >= 3 and len(kn) >= 3 and (n in kn or kn in n):
            best = best or code
    return best


def kapt_info(code, key, cfg):
    its, _ = call(APT_INFO, {"kaptCode": code, "_type": "json"}, key, cfg, "info")
    if not its:
        return None
    it = its[0]
    hh = None
    for f in ("kaptdaCnt", "hoCnt", "kaptDaCnt"):
        if num(it.get(f)):
            hh = int(num(it.get(f))); break
    return {"hh": hh, "ud": ym_of(it.get("kaptUsedate")), "dc": int(num(it.get("kaptDongCnt")) or 0) or None}


# ---------- 3) 전세 ----------
def months(today, n):
    y, m, out = today.year, today.month, []
    for _ in range(n):
        out.append(f"{y}{m:02d}"); m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def rent_rows(gu, ym, key, cfg):
    rows, page = [], 1
    while True:
        its, tc = call(RENT, {"LAWD_CD": gu, "DEAL_YMD": ym, "pageNo": page, "numOfRows": 1000}, key, cfg, "rent")
        rows += its
        if not its or len(its) < 1000 or (tc and len(rows) >= tc):
            return rows
        page += 1
        time.sleep(0.15)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--skip-rent", action="store_true")
    ap.add_argument("--minutes", type=float, default=75, help="이 시간이 지나면 받은 데까지 저장하고 멈춤(나머지는 다음 실행 때)")
    a = ap.parse_args()
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if not key:
        sys.exit("DATA_GO_KR_KEY 환경변수가 없습니다.")
    data_path, cache_path = ROOT / "data/data.json", ROOT / "data/complex_info.json"
    data = json.loads(data_path.read_text(encoding="utf-8"))
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    if cache.get("v") != 2:      # 예전 버전이 승인 전 실패를 '못 찾음'으로 기록한 것 지우기
        cache["miss"] = {}; cache["v"] = 2
        cache.get("_api", {}).pop("list", None)
    cfg, info, miss = cache.setdefault("_api", {}), cache.setdefault("info", {}), cache.setdefault("miss", {})
    sizes = json.loads((ROOT / "data/regions.json").read_text(encoding="utf-8"))["sizes"]
    today = dt.date.today()
    status = {}
    t_end = time.time() + a.minutes * 60
    late = lambda: time.time() > t_end

    def save():
        for c in data["complexes"]:
            for f, v in (info.get(c["k"]) or {}).items():
                if v is not None:
                    c[f] = v
        data_path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        cache_path.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")

    todo = [c for c in data["complexes"] if c["k"] not in info and not (miss.get(c["k"]) and (today - dt.date.fromisoformat(miss[c["k"]])).days < RETRY_DAYS)]
    if a.probe:
        todo = todo[:1] or data["complexes"][:1]

    # 1) 구·시별 공동주택 단지 목록: 단지코드 + 동 이름→법정동코드 표
    calls, idxs, fail_l = 0, {}, None
    for gu in sorted({c["gu"] for c in todo}):
        try:
            idxs[gu] = kapt_index(gu, key, cfg)
        except Exception as e:
            fail_l = str(e); print(f"단지 목록 {gu}: {e}", file=sys.stderr)
            if not idxs:
                break
        if a.probe:
            break
    print(f"단지 목록: {len(idxs)}개 구·시" + (f" · 오류 {fail_l}" if fail_l else ""), file=sys.stderr)

    # 2) 건축물대장: 용적률·건폐율·세대수·사용승인
    ok_b, fail_b, no_lot = 0, None, 0
    for c in todo:
        lot = lot_from(c, idxs.get(c["gu"], ([], {}))[1])
        if not lot:
            no_lot += 1; continue
        if calls >= MAX_CALLS or late():
            break
        if calls and calls % 300 == 0:
            save()
        try:
            r = building(lot, key, cfg); calls += 1
            if r and any(r.values()):
                info[c["k"]] = {k: v for k, v in r.items() if v}; ok_b += 1
        except Exception as e:
            fail_b = str(e)
            if ok_b == 0 and calls <= 1:
                break   # 첫 호출부터 실패하면 활용신청·승인 문제: 건너뜀
        time.sleep(0.1)
    status["건축물대장"] = f"{ok_b}곳" + (f" (오류: {fail_b})" if fail_b and not ok_b else "")
    print(f"건축물대장: 새로 {ok_b}곳 · 지번 없음 {no_lot}곳" + (f" · 오류 {fail_b}" if fail_b else ""), file=sys.stderr)
    save()

    # 3) 공동주택 기본정보로 세대수·입주·동수 보충
    ok_k, fail_k = 0, None
    for c in todo:
        cur = info.get(c["k"]) or {}
        if late():
            break
        if cur.get("hh") and cur.get("ud") or c["gu"] not in idxs or calls >= MAX_CALLS:
            continue
        if calls and calls % 300 == 0:
            save()
        code = kapt_match(c, idxs[c["gu"]][0])
        if not code:
            continue
        try:
            r = kapt_info(code, key, cfg); calls += 1
            if r:
                cur = info.setdefault(c["k"], {})
                for f, v in r.items():
                    if v and not cur.get(f):
                        cur[f] = v
                ok_k += 1
        except Exception as e:
            fail_k = str(e)
            if ok_k == 0:
                break
        time.sleep(0.1)
    if late():
        print(f"시간 한도({a.minutes:.0f}분)로 여기까지 저장했어요. 나머지 단지는 다음 실행 때 이어서 받아요.", file=sys.stderr)
    if ok_b + ok_k > 0 and not late():          # API가 실제로 됐을 때만 '못 찾음'으로 기억(승인 전 실패는 다음에 다시)
        for c in todo:
            if c["k"] not in info:
                miss[c["k"]] = today.isoformat()
    status["공동주택 기본정보"] = f"{ok_k}곳" + (f" (오류: {fail_k})" if fail_k and not ok_k else "")
    print(f"공동주택 기본정보: 새로 {ok_k}곳" + (f" · 오류 {fail_k}" if fail_k else ""), file=sys.stderr)
    save()

    # 4) 전세 보증금 중앙값 (매주 새로)
    if not a.skip_rent:
        by_key, by_name = {c["k"]: c for c in data["complexes"]}, {}
        for c in data["complexes"]:
            by_name[(c["gu"], c["umd"], norm(c["name"]))] = c
        dep, n_rows, fail_r = {}, 0, None
        cut = (today - dt.timedelta(days=RENT_MONTHS * 30.5)).isoformat()
        r_end = time.time() + 15 * 60
        for gu in data["regions"]:
            if time.time() > r_end:
                print("전세: 시간 한도로 일부 구·시는 다음 실행 때", file=sys.stderr); break
            try:
                for ym in months(today, 2 if a.probe else RENT_MONTHS):
                    for it in rent_rows(gu, ym, key, cfg):
                        if num(it.get("monthlyRent")) not in (0, None):
                            continue
                        d = num(it.get("deposit"))
                        area = num(it.get("excluUseAr"))
                        if not d or not area:
                            continue
                        try:
                            date = f"{int(it['dealYear']):04d}-{int(it['dealMonth']):02d}-{int(it['dealDay']):02d}"
                        except (KeyError, ValueError):
                            continue
                        if date < cut:
                            continue
                        seq = it.get("aptSeq") or ""
                        c = by_key.get(seq if "-" in seq else f"{gu}-{seq}") if seq else None
                        c = c or by_name.get((gu, it.get("umdNm", "").strip(), norm(it.get("aptNm"))))
                        z = next((s for s, (lo, hi) in sizes.items() if lo <= area <= hi), None)
                        if c and z:
                            dep.setdefault((c["k"], z), []).append(d / 10000); n_rows += 1
                    time.sleep(0.15)
            except Exception as e:
                fail_r = str(e); print(f"전월세 {gu}: {e}", file=sys.stderr)
                if n_rows == 0:
                    break
            if a.probe:
                break
        for c in data["complexes"]:
            for z, t in c["s"].items():
                v = dep.get((c["k"], z))
                if v:
                    t["js"] = round(statistics.median(v), 2); t["jn"] = len(v)
        status["전세"] = f"{len(dep)}개 단지·면적" + (f" (오류: {fail_r})" if fail_r and not dep else "")
        print(f"전세: 거래 {n_rows}건 → {len(dep)}개 단지·면적" + (f" · 오류 {fail_r}" if fail_r else ""), file=sys.stderr)

    data["info"] = status
    save()
    have = lambda f: sum(1 for c in data["complexes"] if c.get(f))
    print(f"완료: 세대수 {have('hh')} · 용적률 {have('far')} · 입주 {have('ud')} / 단지 {len(data['complexes'])}곳 (이번 호출 {calls}건)", file=sys.stderr)


if __name__ == "__main__":
    main()
