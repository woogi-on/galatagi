"""가짜 국토부 응답(XML)을 만든다. 실제 응답과 같은 필드 이름을 쓴다."""
from pathlib import Path

OUT = Path(__file__).parent / "fixtures"
OUT.mkdir(exist_ok=True)

def item(seq, apt, umd, area, amount, y, m, d, floor, build, cancel=""):
    return (f"<item><aptSeq>{seq}</aptSeq><aptNm>{apt}</aptNm><umdNm>{umd}</umdNm><excluUseAr>{area}</excluUseAr>"
            f"<dealAmount>{amount:,}</dealAmount><dealYear>{y}</dealYear><dealMonth>{m}</dealMonth>"
            f"<dealDay>{d}</dealDay><floor>{floor}</floor><buildYear>{build}</buildYear>"
            f"<cdealType>{cancel}</cdealType></item>")

def write(gu, ym, items):
    xml = (f'<?xml version="1.0" encoding="UTF-8"?><response><header><resultCode>000</resultCode>'
           f"<resultMsg>OK</resultMsg></header><body><items>{''.join(items)}</items><numOfRows>1000</numOfRows>"
           f"<pageNo>1</pageNo><totalCount>{len(items)}</totalCount></body></response>")
    (OUT / f"{gu}_{ym}.xml").write_text(xml, encoding="utf-8")

write("11560", "202611", [
    item("11560-101", "당산현대5차", "당산동5가", 59.9, 163000, 2026, 11, 3, 8, 2000),
    item("11560-101", "당산현대5차", "당산동5가", 59.9, 99000, 2026, 11, 5, 9, 2000),   # 이상치
    item("11560-101", "당산현대5차", "당산동5가", 59.9, 170000, 2026, 11, 9, 1, 2000),  # 1층
])
write("11560", "202610", [
    item("11560-101", "당산현대5차", "당산동5가", 59.9, 160000, 2026, 10, 20, 12, 2000),
    item("11560-101", "당산현대5차", "당산동5가", 59.9, 175000, 2026, 10, 21, 7, 2000, "O"),  # 해제
    item("11560-101", "당산현대5차", "당산동5가", 84.9, 210000, 2026, 10, 22, 7, 2000),
    item("11560-102", "영등포삼환", "당산동3가", 59.8, 145000, 2026, 10, 2, 5, 1999),
])
write("11560", "202601", [
    item("11560-102", "영등포삼환", "당산동3가", 59.8, 138000, 2026, 1, 12, 9, 1999),
])
write("11590", "202609", [
    item("11590-201", "사당우성2단지", "사당동", 59.7, 166000, 2026, 9, 14, 6, 1993),
    item("11590-201", "사당우성2단지", "사당동", 59.7, 168000, 2026, 9, 18, 10, 1993),
    item("11590-201", "사당우성2단지", "사당동", 59.7, 165000, 2026, 10, 3, 4, 1993),
])
