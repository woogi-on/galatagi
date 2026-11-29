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
개인 정보는 다루지 않는다. 표준 라이브러리만 사용한다.
"""
import argparse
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
MONTHS_BACK = 12
RECENT_MONTHS = 6
OUTLIER = 0.15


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


def summarize(deals, today):
    deals = sorted(deals, key=lambda d: d["date"], reverse=True)
    cut = (today - dt.timedelta(days=RECENT_MONTHS * 30.5)).isoformat()
    use = [d for d in deals if d["date"] >= cut]
    basis = "6m"
    if len(use) < 3:
        use, basis = deals[:5], "5"
    med = statistics.median(d["price"] for d in use)
    kept = [d for d in use if abs(d["price"] - med) / med <= OUTLIER] or use
    med = statistics.median(d["price"] for d in kept)
    monthly = {}
    for d in deals:
        if abs(d["price"] - med) / med > 0.25:  # 추이에서도 튀는 거래는 뺌
            continue
        monthly.setdefault(d["date"][:7], []).append(d["price"])
    r = lambda v: round(v, 2)
    return {
        "lo": r(min(d["price"] for d in kept)), "hi": r(max(d["price"] for d in kept)), "med": r(med),
        "n": len(kept), "b": basis,
        "last": [kept[0]["date"], r(kept[0]["price"]), kept[0]["floor"]],
        "m": [[ym, r(statistics.median(v)), len(v)] for ym, v in sorted(monthly.items())],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", help="실제 API 대신 이 폴더의 {구코드}_{YYYYMM}.xml 사용")
    ap.add_argument("--today", help="기준일 YYYY-MM-DD (테스트용)")
    a = ap.parse_args()

    today = dt.date.fromisoformat(a.today) if a.today else dt.date.today()
    cfg = json.loads((ROOT / "data/regions.json").read_text(encoding="utf-8"))
    sizes = cfg["sizes"]
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if not a.fixtures and not key:
        sys.exit("DATA_GO_KR_KEY 환경변수에 공공데이터포털 인증키를 넣어주세요.")

    out = []
    for gu, gname in cfg["regions"].items():
        rows = []
        for ym in months(today, MONTHS_BACK):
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
        for g in groups.values():
            g["s"] = {s: summarize(v, today) for s, v in sorted(g.pop("_d").items())}
            out.append(g)
        print(f"{gname}: 거래 {len(rows)}건 · 단지 {len(groups)}곳", file=sys.stderr)

    out.sort(key=lambda g: (g["gu"], g["umd"], g["name"]))
    data = {
        "updated": dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).strftime("%Y-%m-%d %H:%M"),
        "asOf": today.isoformat(), "source": "국토교통부 아파트 매매 실거래가",
        "regions": cfg["regions"], "sizes": list(sizes), "complexes": out,
    }
    (ROOT / "data/data.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"완료: 단지 {len(out)}곳 → data/data.json", file=sys.stderr)


if __name__ == "__main__":
    main()
