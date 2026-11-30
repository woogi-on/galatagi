#!/usr/bin/env python3
"""국토교통부 아파트 매매 실거래가 API로 data/regions.json 지역의 모든 단지 시세를 모아 data/data.json을 만든다.

사용법
  DATA_GO_KR_KEY=발급받은키 python3 scripts/fetch_trades.py
  python3 scripts/fetch_trades.py --fixtures tests/fixtures --today 2026-11-29   # 키 없이 테스트

단지·면적별 시세 규칙
  - 면적 구간(sizes, 기본 59㎡=58~61, 84㎡=83~86)
  - 해제된 거래(cdealType=O)와 1층 이하 제외
  - 최근 6개월 거래로 계산, 3건 미만이면 최근 12개월 중 가장 최근 5건
  - 중앙값에서 15% 넘게 벗어난 거래는 이상치로 제외
새 실거래 알림: 단지·면적별 최근 75일 거래 목록("r")을 넣어 앱이 새로 신고된 거래를 알아챔
급매 의심: 최근 3개월 중개거래 중 같은 단지·면적의 최근 12개월 다른 거래 중앙값보다 10~35% 싼 거래
3년 추이: 월별 중앙값을 data/history.json에 누적. 처음 한 번 --months 36으로 돌리면 3년치가 채워짐
개인 정보는 다루지 않는다. 표준 라이브러리만 사용한다.
"""
import argparse, re
import datetime as dt
import json
import os
import statistics
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENDPOINT = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade"
MONTHS_BACK = 12      # 시세 계산에 쓰는 기간
RECENT_MONTHS = 6
OUTLIER = 0.15
HISTORY_KEEP = 60     # history.json에 남기는 최대 개월 수
SPARK_MONTHS = 36     # 앱 그래프에 보내는 개월 수
QUICK_DAYS = 92       # 급매 의심을 찾는 최근 기간
QUICK_MIN, QUICK_MAX = 0.10, 0.35
RECENT_LIST_DAYS = 75  # 앱의 '새 실거래 알림'용으로 최근 거래 목록을 넣는 기간(신고 기한 30일 + 여유)   # 기준가 대비 10~35% 싼 거래만 (그보다 싸면 특수거래로 보고 제외)


def months(today, n):
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        out.append(f"{y}{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def text(item, *names):
    for n in names:
        el = item.find(n)
        if el is not None and el.text is not None:
            return el.text.strip()
    return ""


def lot_of(sgg, umd, bon, bu, jibun):
    """건축물대장 조회용 지번 [시군구코드, 법정동코드, 본번, 부번] (없으면 None)"""
    if not (sgg and umd):
        return None
    if not bon and jibun:
        m = re.match(r"\s*(?:산\s*)?(\d+)(?:-(\d+))?", jibun)
        if m:
            bon, bu = m.group(1), m.group(2) or "0"
    if not bon or not bon.strip("0"):
        return None
    return [sgg.zfill(5), umd.zfill(5), bon.zfill(4), (bu or "0").zfill(4)]


def parse(xml_bytes):
    root = ET.fromstring(xml_bytes)
    code = text(root, "header/resultCode")
    if code and code not in ("00", "000"):
        raise RuntimeError(f"API 오류 {code}: {text(root, 'header/resultMsg')}")
    if root.tag != "response":
        msg = text(root, "cmmMsgHeader/returnAuthMsg", "cmmMsgHeader/errMsg") or root.tag
        raise RuntimeError(f"API 오류: {msg} (인증키·활용신청 상태를 확인하세요)")
    total = int(text(root, "body/totalCount") or 0)
    rows = []
    for it in root.iter("item"):
        try:
            rows.append({
                "seq": text(it, "aptSeq"),
                "apt": text(it, "aptNm"),
                "umd": text(it, "umdNm"),
                "area": float(text(it, "excluUseAr") or 0),
                "price": int(text(it, "dealAmount").replace(",", "")) / 10000,  # 억
                "floor": int(text(it, "floor") or 0),
                "date": f"{int(text(it, 'dealYear')):04d}-{int(text(it, 'dealMonth')):02d}-{int(text(it, 'dealDay')):02d}",
                "build": int(text(it, "buildYear") or 0),
                "cancel": text(it, "cdealType").upper() == "O",
                "direct": "직거래" in text(it, "dealingGbn"),
                "jibun": text(it, "jibun"),
                "lot": lot_of(text(it, "sggCd"), text(it, "umdCd"), text(it, "bonbun"), text(it, "bubun"), text(it, "jibun")),
            })
        except (ValueError, TypeError):
            continue
    return rows, total


def fetch_live(key, gu, ym):
    k = key if "%" in key else urllib.parse.quote(key, safe="")
    rows, page = [], 1
    while True:
        q = f"serviceKey={k}&LAWD_CD={gu}&DEAL_YMD={ym}&pageNo={page}&numOfRows=1000"
        last = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(f"{ENDPOINT}?{q}", timeout=30) as r:
                    got, total = parse(r.read())
                break
            except RuntimeError:
                raise
            except Exception as e:  # 네트워크 일시 오류는 재시도
                last = e
                time.sleep(2 * (attempt + 1))
        else:
            raise RuntimeError(f"{gu} {ym} 요청 실패: {last}")
        rows += got
        if len(rows) >= total or not got:
            return rows
        page += 1


def fetch_fixture(folder, gu, ym):
    p = Path(folder) / f"{gu}_{ym}.xml"
    return parse(p.read_bytes())[0] if p.exists() else []


def monthly_medians(deals):
    """월별 중앙값. 직거래는 빼고, 앞뒤 6개월 거래 중앙값보다 25% 넘게 벗어난 거래도 뺌."""
    deals = [d for d in deals if not d["direct"]] or deals
    days = [dt.date.fromisoformat(d["date"]) for d in deals]
    by = {}
    for d, day in zip(deals, days):
        near = [o["price"] for o, od in zip(deals, days) if abs((od - day).days) <= 183]
        ref = statistics.median(near)
        if len(near) >= 3 and abs(d["price"] - ref) / ref > 0.25:
            continue
        by.setdefault(d["date"][:7], []).append(d["price"])
    return {ym: [round(statistics.median(v), 2), len(v)] for ym, v in by.items()}


def quick_deals(deals, today):
    """최근 QUICK_DAYS 안의 중개거래 중, 같은 단지·면적의 최근 12개월 다른 거래 중앙값보다 10~35% 싼 것."""
    cut = (today - dt.timedelta(days=QUICK_DAYS)).isoformat()
    out = []
    for d in deals:
        if d["date"] < cut or d["direct"]:
            continue
        others = [o["price"] for o in deals if o is not d and not o["direct"]]
        if len(others) < 3:
            continue
        base = statistics.median(others)
        others = [p for p in others if abs(p - base) / base <= 0.3] or others
        base = statistics.median(others)
        pct = (base - d["price"]) / base
        if QUICK_MIN <= pct <= QUICK_MAX:
            out.append([d["date"], round(d["price"], 2), d["floor"], round(pct * 100), round(base, 2)])
    return sorted(out, reverse=True)


def growth(h, today):
    """history(월별 [중앙값, 건수])로 연평균 상승률(%) 계산: 최근 6개월 vs 약 3년 전·5년 전 1년 구간"""
    def avg(lo_m, hi_m):
        keys = {f"{ym[:4]}-{ym[4:]}" for ym in months(today, hi_m)} - {f"{ym[:4]}-{ym[4:]}" for ym in months(today, lo_m)}
        v = [h[k] for k in keys if k in h]
        n = sum(x[1] for x in v)
        return (sum(x[0] * x[1] for x in v) / n, n) if n else (None, 0)
    now, nn = avg(0, 6)
    if not now:
        return None, None
    out = []
    for lo_m, hi_m, yrs in ((30, 42, 2.75), (48, 60, 4.25)):
        old, no = avg(lo_m, hi_m)
        out.append(round(((now / old) ** (1 / yrs) - 1) * 100, 1) if old and no >= 2 and nn >= 2 else None)
    return out[0], out[1]


def summarize(deals, today):
    cut12 = (today - dt.timedelta(days=MONTHS_BACK * 30.5)).isoformat()
    all12 = [d for d in deals if d["date"] >= cut12]
    if not all12:
        return None
    q = quick_deals(all12, today)
    cut_r = (today - dt.timedelta(days=RECENT_LIST_DAYS)).isoformat()
    recent = sorted([d for d in all12 if d["date"] >= cut_r], key=lambda d: (d["date"], d["price"]), reverse=True)
    deals = sorted([d for d in all12 if not d["direct"]] or all12, key=lambda d: d["date"], reverse=True)  # 시세엔 직거래 제외
    cut = (today - dt.timedelta(days=RECENT_MONTHS * 30.5)).isoformat()
    use = [d for d in deals if d["date"] >= cut]
    basis = "6m"
    if len(use) < 3:
        use, basis = deals[:5], "5"
    med = statistics.median(d["price"] for d in use)
    kept = [d for d in use if abs(d["price"] - med) / med <= OUTLIER] or use
    med = statistics.median(d["price"] for d in kept)
    r = lambda v: round(v, 2)
    # 1년 지표: 거래 수(취소·1층 제외, 직거래 포함)와 최고가(직거래 제외)
    cut1y = (today - dt.timedelta(days=365)).isoformat()
    y1 = [d for d in all12 if d["date"] >= cut1y]
    y1x = [d for d in y1 if not d["direct"]] or y1
    top = max(y1x, key=lambda d: d["price"]) if y1x else None
    return {
        "n1": len(y1),
        "x1": [top["date"], r(top["price"]), top["floor"]] if top else None,
        "lo": r(min(d["price"] for d in kept)), "hi": r(max(d["price"] for d in kept)), "med": r(med),
        "n": len(kept), "b": basis,
        "last": [kept[0]["date"], r(kept[0]["price"]), kept[0]["floor"]],
        "q": q,
        "r": [[d["date"], round(d["price"], 2), d["floor"]] + ([1] if d["direct"] else []) for d in recent],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", help="실제 API 대신 이 폴더의 {구코드}_{YYYYMM}.xml 사용")
    ap.add_argument("--today", help="기준일 YYYY-MM-DD (테스트용)")
    ap.add_argument("--months", type=int, default=MONTHS_BACK, help="받아올 개월 수(처음 한 번 36으로 돌리면 3년 추이가 채워짐)")
    a = ap.parse_args()

    today = dt.date.fromisoformat(a.today) if a.today else dt.date.today()
    cfg = json.loads((ROOT / "data/regions.json").read_text(encoding="utf-8"))
    sizes = cfg["sizes"]
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if not a.fixtures and not key:
        sys.exit("DATA_GO_KR_KEY 환경변수에 공공데이터포털 인증키를 넣어주세요.")

    n_months = max(a.months, MONTHS_BACK)
    fetched = months(today, n_months)
    hist_path = ROOT / "data/history.json"
    hist = json.loads(hist_path.read_text(encoding="utf-8")) if hist_path.exists() else {}
    out, quick = [], []
    for gu, gname in cfg["regions"].items():
        rows = []
        for ym in fetched:
            rows += fetch_fixture(a.fixtures, gu, ym) if a.fixtures else fetch_live(key, gu, ym)
            if not a.fixtures:
                time.sleep(0.15)
        groups = {}
        for d in rows:
            if d["cancel"] or d["floor"] <= 1:
                continue
            size = next((s for s, (lo, hi) in sizes.items() if lo <= d["area"] <= hi), None)
            if not size:
                continue
            k = (d["seq"] if "-" in d["seq"] else f"{gu}-{d['seq']}") if d["seq"] else f"{gu}-{d['umd']}-{d['apt']}-{d['build']}"
            g = groups.setdefault(k, {"k": k, "gu": gu, "umd": d["umd"], "name": d["apt"], "build": d["build"], "_d": {}})
            g["_d"].setdefault(size, []).append(d)
            if d.get("lot") and "j" not in g:
                g["j"] = d["lot"]
            if d.get("jibun") and "jb" not in g:
                g["jb"] = d["jibun"]
        for g in groups.values():
            dd = g.pop("_d")
            g["s"] = {}
            for s, v in sorted(dd.items()):
                # 월별 중앙값을 history에 누적: 이번에 받은 달은 새 값으로 덮고, 거래가 사라진 달은 지움
                h = hist.setdefault(g["k"], {}).setdefault(s, {})
                mm = monthly_medians(v)
                for ym in fetched:
                    key_ym = f"{ym[:4]}-{ym[4:]}"
                    if key_ym in mm:
                        h[key_ym] = mm[key_ym]
                    else:
                        h.pop(key_ym, None)
                sm = summarize(v, today)
                if not sm:
                    continue
                sm["m"] = [[ym, *h[ym]] for ym in sorted(h)[-SPARK_MONTHS:]]
                g3, g5 = growth(h, today)
                if g3 is not None: sm["g3"] = g3
                if g5 is not None: sm["g5"] = g5
                g["s"][s] = sm
                for q in sm["q"]:
                    quick.append([g["k"], s] + q)
            if g["s"]:
                out.append(g)
        print(f"{gname}: 거래 {len(rows)}건 · 단지 {len(groups)}곳", file=sys.stderr)

    out.sort(key=lambda g: (g["gu"], g["umd"], g["name"]))
    # history 정리: 오래된 달은 HISTORY_KEEP개월까지만
    keep_from = f"{months(today, HISTORY_KEEP)[-1][:4]}-{months(today, HISTORY_KEEP)[-1][4:]}"
    for k in list(hist):
        for s in list(hist[k]):
            hist[k][s] = {ym: v for ym, v in sorted(hist[k][s].items()) if ym >= keep_from}
            if not hist[k][s]:
                del hist[k][s]
        if not hist[k]:
            del hist[k]
    hist_path.write_text(json.dumps(hist, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    quick.sort(key=lambda q: q[2], reverse=True)
    data = {
        "updated": dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).strftime("%Y-%m-%d %H:%M"),
        "asOf": today.isoformat(), "source": "국토교통부 아파트 매매 실거래가",
        "regions": cfg["regions"], "sizes": list(sizes), "complexes": out,
        "quick": quick, "quickRule": {"days": QUICK_DAYS, "min": QUICK_MIN, "max": QUICK_MAX},
    }
    (ROOT / "data/data.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"완료: 단지 {len(out)}곳 · 급매 의심 {len(quick)}건 · 추이 {n_months}개월 반영 → data/data.json, data/history.json", file=sys.stderr)


if __name__ == "__main__":
    main()
