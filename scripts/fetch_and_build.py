#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/fetch_and_build.py
读取 config/managers.json -> 采集并清洗公募/私募基金持仓 -> 生成前端看板所需的 JSON/JS 数据（并可选导出 Excel）。
专为 GitHub Actions 定时运行 + GitHub Pages 静态托管设计。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import time
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urljoin

import pandas as pd
import requests
from openpyxl.utils import get_column_letter
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    from bs4 import BeautifulSoup, Tag
except ImportError:
    BeautifulSoup = None
    Tag = object  # type: ignore[misc, assignment]

try:
    import akshare as ak
except ImportError:
    ak = None

warnings.simplefilter(action="ignore", category=FutureWarning)

INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STOCK_CODE_RE = re.compile(r"^\d{1,6}$")
PERCENT_RE = re.compile(r"^\d+(?:\.\d+)?%?$")
QUARTER_RE = re.compile(r"(\d{4})\D*?([1-4])")

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

PRIVATE_COLUMNS = [
    "股票",
    "股票代码",
    "持股数量(万股)",
    "占总股本比例",
    "持股变动",
    "报告期",
    "基金经理",
    "表格类型",
    "基金名称",
]


@dataclass(frozen=True)
class PrivateFundConfig:
    manager: str
    codes: Tuple[str, ...]
    page_type: str
    funds: Tuple[str, ...]


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")


def now_beijing_str() -> str:
    tz_bj = timezone(timedelta(hours=8))
    return datetime.now(tz_bj).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")


def clean_text(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    text = INVISIBLE_CHARS_RE.sub("", str(value))
    return re.sub(r"\s+", " ", text).strip()


def normalize_stock_code(code: object) -> str:
    raw = clean_text(code)
    if not raw:
        return ""
    if re.match(r"^\d+\.0$", raw):
        raw = raw[:-2]
    digits = raw if raw.isdigit() else ""
    if 1 <= len(digits) <= 6:
        return digits.zfill(6)
    return raw


def normalize_quarter(value: object) -> str:
    raw = clean_text(value)
    match = QUARTER_RE.search(raw)
    if match:
        return f"{match.group(1)}Q{match.group(2)}"
    return raw


def quarter_to_date(quarter_str: str) -> str:
    m = QUARTER_RE.search(quarter_str)
    if not m:
        return quarter_str
    yr, q = m.group(1), m.group(2)
    end_map = {"1": "03-31", "2": "06-30", "3": "09-30", "4": "12-31"}
    return f"{yr}-{end_map.get(q, '12-31')}"


def parse_float(value: object) -> Optional[float]:
    raw = clean_text(value).replace(",", "")
    if not raw:
        return None
    raw = re.sub(r"(万股|股)$", "", raw).strip()
    try:
        return float(raw)
    except ValueError:
        return None


def build_http_session(cookie: Optional[str] = None, retries: int = 3) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=retries,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET"]),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Connection": "keep-alive",
        "User-Agent": DEFAULT_USER_AGENT,
    }
    if cookie:
        headers["Cookie"] = cookie.strip()
    session.headers.update(headers)
    return session


# =============================================================================
# 公募基金采集
# =============================================================================

class PublicFundCollector:
    def __init__(self, delay_range: Tuple[float, float] = (0.2, 0.5)) -> None:
        self._cache: Dict[Tuple[str, str], pd.DataFrame] = {}
        self._delay_range = delay_range

    def fetch_year_holdings(self, code: str, year: str) -> pd.DataFrame:
        key = (code, str(year))
        if key in self._cache:
            return self._cache[key].copy()
        if ak is None:
            raise RuntimeError("未安装 akshare，无法拉取公募基金数据")
        try:
            df = ak.fund_portfolio_hold_em(symbol=code, date=str(year))
            time.sleep(random.uniform(*self._delay_range))
        except Exception as exc:
            logging.warning("拉取公募基金 %s (%s) 失败: %s", code, year, exc)
            df = pd.DataFrame()

        if df is None or df.empty:
            self._cache[key] = pd.DataFrame()
            return pd.DataFrame()

        cleaned = df.copy()
        if "季度" in cleaned.columns:
            cleaned["季度"] = cleaned["季度"].map(normalize_quarter)
            cleaned = cleaned[cleaned["季度"].str.fullmatch(str(year) + r"Q[1-4]")].copy()
        if "股票代码" in cleaned.columns:
            cleaned["股票代码"] = cleaned["股票代码"].map(clean_text)
        if "股票名称" in cleaned.columns:
            cleaned["股票名称"] = cleaned["股票名称"].map(clean_text)
        for num_col in ("占净值比例", "持仓市值", "持股数"):
            if num_col in cleaned.columns:
                cleaned[num_col] = pd.to_numeric(cleaned[num_col], errors="coerce")

        self._cache[key] = cleaned
        return cleaned.copy()

    def fetch_multi_year(self, code: str, years: Iterable[str]) -> pd.DataFrame:
        dfs = []
        for yr in sorted({str(y) for y in years}):
            d = self.fetch_year_holdings(code, yr)
            if not d.empty:
                dfs.append(d)
        return pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()

    def get_top_holdings(self, manager: str, code: str, years: Sequence[str], top_n: int = 10) -> List[Dict[str, Any]]:
        data = self.fetch_multi_year(code, years)
        required = {"季度", "股票代码", "股票名称", "占净值比例", "持仓市值"}
        if data.empty or not required.issubset(data.columns):
            return []

        records: List[Dict[str, Any]] = []
        for quarter, group in data.groupby("季度", sort=False):
            sg = group.sort_values("持仓市值", ascending=False)
            if top_n > 0:
                sg = sg.head(top_n)
            for rank, (_, r) in enumerate(sg.iterrows(), start=1):
                shares_val = r.get("持股数") if "持股数" in sg.columns else None
                ratio_val = r.get("占净值比例")
                mv_val = r.get("持仓市值")
                records.append({
                    "fund_category": "公募基金",
                    "manager": clean_text(manager),
                    "fund_code": str(code).zfill(6),
                    "fund_name": f"{clean_text(manager)} ({str(code).zfill(6)})",
                    "rank": rank,
                    "quarter": str(quarter),
                    "report_date": quarter_to_date(str(quarter)),
                    "stock_code": clean_text(r["股票代码"]),
                    "stock_name": clean_text(r["股票名称"]),
                    "shares": None if pd.isna(shares_val) else round(float(shares_val), 2),
                    "market_value": None if pd.isna(mv_val) else round(float(mv_val), 2),
                    "ratio": None if pd.isna(ratio_val) else f"{float(ratio_val):.2f}%",
                    "change": "重仓",
                    "table_type": f"公募季报前{top_n}",
                })
        return records

    def get_holding_changes(self, manager: str, code: str, s1: str, s2: str) -> List[Dict[str, Any]]:
        s1_n, s2_n = normalize_quarter(s1), normalize_quarter(s2)
        needed_years = sorted({s1_n[:4], s2_n[:4]})
        data = self.fetch_multi_year(code, needed_years)
        required = {"季度", "股票代码", "股票名称", "持股数", "持仓市值", "占净值比例"}
        if data.empty or not required.issubset(data.columns):
            return []

        df1 = data.loc[data["季度"] == s1_n, ["股票代码", "股票名称", "持股数", "持仓市值", "占净值比例"]].drop_duplicates("股票代码")
        df2 = data.loc[data["季度"] == s2_n, ["股票代码", "股票名称", "持股数", "持仓市值", "占净值比例"]].drop_duplicates("股票代码")
        if df1.empty or df2.empty:
            return []

        merged = pd.merge(df1, df2, on="股票代码", how="outer", suffixes=("_1", "_2"))
        records: List[Dict[str, Any]] = []
        for _, r in merged.iterrows():
            sh1 = None if pd.isna(r["持股数_1"]) else float(r["持股数_1"])
            sh2 = None if pd.isna(r["持股数_2"]) else float(r["持股数_2"])
            diff = None if (sh1 is None or sh2 is None) else round(sh2 - sh1, 2)
            pct = None if (diff is None or sh1 in (None, 0)) else round(diff / sh1 * 100, 2)

            if sh1 is None and sh2 and sh2 > 0:
                action = "新进披露"
            elif sh2 is None and sh1 and sh1 > 0:
                action = "本期未披露"
            elif sh1 == 0 and sh2 and sh2 > 0:
                action = "新进"
            elif sh2 == 0 and sh1 and sh1 > 0:
                action = "清仓/退出"
            elif diff is None:
                action = "待比对"
            elif diff > 0:
                action = "增持"
            elif diff < 0:
                action = "减持"
            else:
                action = "未变"

            if action == "本期未披露":
                continue
            name = clean_text(r["股票名称_2"]) or clean_text(r["股票名称_1"])
            records.append({
                "fund_category": "公募基金",
                "manager": clean_text(manager),
                "fund_code": str(code).zfill(6),
                "fund_name": f"{clean_text(manager)} ({str(code).zfill(6)})",
                "stock_code": clean_text(r["股票代码"]),
                "stock_name": name,
                "s1": s1_n,
                "s2": s2_n,
                "report_date": quarter_to_date(s2_n),
                "s1_shares": None if sh1 is None else round(sh1, 2),
                "s2_shares": None if sh2 is None else round(sh2, 2),
                "shares": None if sh2 is None else round(sh2, 2),
                "shares_diff": diff,
                "shares_diff_pct": pct,
                "ratio": None if pd.isna(r["占净值比例_2"]) else f"{float(r['占净值比例_2']):.2f}%",
                "change": action,
                "table_type": f"公募变动({s1_n}->{s2_n})",
            })
        return records


# =============================================================================
# 私募基金解析与清洗
# =============================================================================

def _extract_table_headers(table: Tag) -> List[str]:
    thead = table.find("thead")
    header_row = thead.find("tr") if thead else table.find("tr")
    if not header_row:
        return []
    return [clean_text(c.get_text()) for c in header_row.find_all(["th", "td"])]


def _is_non_holding_table(headers: Sequence[str], title: str) -> bool:
    joined = " ".join(headers) + " " + title
    if any(kw in joined for kw in ("限售", "解禁", "减持计划", "质押", "增减持明细")):
        return True
    if headers and not any(k in joined for k in ("持股", "股数", "股票", "代码", "股东")):
        return True
    return False


def _map_header_indices(headers: Sequence[str]) -> Dict[str, int]:
    mapping: Dict[str, int] = {}
    for idx, text in enumerate(headers):
        if any(k in text for k in ("基金", "股东名称", "产品", "机构")):
            mapping.setdefault("fund_name", idx)
        elif "代码" in text:
            mapping.setdefault("stock_code", idx)
        elif any(k in text for k in ("股票名称", "股票简称", "证券名称", "名称", "股票")):
            mapping.setdefault("stock_name", idx)
        elif any(k in text for k in ("持股数", "持股数量", "期末持股")):
            mapping.setdefault("shares", idx)
        elif any(k in text for k in ("比例", "占总股本", "占流通")):
            mapping.setdefault("ratio", idx)
        elif any(k in text for k in ("变动", "增减")):
            mapping.setdefault("change", idx)
        elif any(k in text for k in ("报告期", "截止日", "日期", "时间")):
            mapping.setdefault("report_date", idx)
    return mapping


def _extract_cell_text(cell: Optional[Tag]) -> str:
    if cell is None:
        return ""
    font = cell.find("font")
    return clean_text(font.get_text() if font else cell.get_text())


def _is_valid_holding_row(row_data: Dict[str, object]) -> bool:
    code = normalize_stock_code(row_data.get("股票代码"))
    shares = parse_float(row_data.get("持股数量(万股)"))
    report_date = clean_text(row_data.get("报告期"))
    change = clean_text(row_data.get("持股变动"))
    return bool(
        code
        and STOCK_CODE_RE.match(code)
        and shares is not None
        and shares > 0
        and DATE_RE.match(report_date)
        and not DATE_RE.match(change)
    )


def parse_niusans_html(html_content: str, fund_manager: str) -> pd.DataFrame:
    if BeautifulSoup is None:
        raise RuntimeError("未安装 beautifulsoup4")
    soup = BeautifulSoup(html_content, "html.parser")
    tables = soup.find_all("table", class_="nslists")
    if not tables:
        content_div = soup.find("div", class_="content")
        tables = content_div.find_all("table") if content_div else soup.find_all("table")

    records: List[Dict[str, object]] = []
    for table in tables:
        prev_h2 = table.find_previous("h2")
        table_title = clean_text(prev_h2.get_text().replace("·", "")) if prev_h2 else "未知表格"
        headers = _extract_table_headers(table)
        if _is_non_holding_table(headers, table_title):
            continue
        col_map = _map_header_indices(headers)

        for row in table.find_all("tr")[1:]:
            cells = row.find_all("td")
            if len(cells) < 6:
                continue

            def get_by(key: str, default_idx: Optional[int] = None) -> Optional[Tag]:
                idx = col_map.get(key, default_idx)
                return cells[idx] if idx is not None and 0 <= idx < len(cells) else None

            fund_name = _extract_cell_text(get_by("fund_name", 1))
            name_cell = get_by("stock_name", 2)
            code_cell = get_by("stock_code", 3)
            stock_name = _extract_cell_text(name_cell)
            stock_code = normalize_stock_code(_extract_cell_text(code_cell))

            if name_cell is not None:
                links = [clean_text(a.get_text()) for a in name_cell.find_all("a") if clean_text(a.get_text())]
                if len(links) >= 2:
                    for item in links:
                        if STOCK_CODE_RE.match(item):
                            stock_code = normalize_stock_code(item)
                        else:
                            stock_name = item
            if STOCK_CODE_RE.match(stock_name):
                for c in cells[1:5]:
                    txt = _extract_cell_text(c)
                    if txt and txt != fund_name and not STOCK_CODE_RE.match(txt) and parse_float(txt) is None:
                        if not DATE_RE.match(txt) and txt not in ("新进", "增持", "减持", "未变", "不变"):
                            stock_name = txt
                            break

            shares_text = _extract_cell_text(get_by("shares", 4))
            ratio_cell = row.find("td", class_="ltbl") or get_by("ratio", 5)
            ratio_text = _extract_cell_text(ratio_cell)
            if ratio_text and not PERCENT_RE.match(ratio_text):
                ratio_text = next(
                    (_extract_cell_text(c) for c in cells if "%" in _extract_cell_text(c) and PERCENT_RE.match(_extract_cell_text(c))),
                    "",
                )
            elif ratio_text and "%" not in ratio_text:
                if "ratio" in col_map or (ratio_cell is not None and "ltbl" in (ratio_cell.get("class") or [])):
                    ratio_text = f"{ratio_text}%"
                else:
                    ratio_text = ""

            change_cell = row.find("td", class_="cgbd")
            change_text = _extract_cell_text(change_cell)
            if change_text not in ("新进", "增持", "减持", "未变", "不变"):
                change_text = next(
                    (_extract_cell_text(c) for c in cells if _extract_cell_text(c) in ("新进", "增持", "减持", "未变", "不变")),
                    change_text,
                )

            date_cell = row.find("td", class_="ltdate") or get_by("report_date", 8)
            report_date = _extract_cell_text(date_cell)
            if not DATE_RE.match(report_date):
                report_date = next(
                    (_extract_cell_text(c) for c in reversed(cells) if DATE_RE.match(_extract_cell_text(c))),
                    report_date,
                )

            row_data = {
                "股票": stock_name,
                "股票代码": stock_code,
                "持股数量(万股)": parse_float(shares_text),
                "占总股本比例": ratio_text or None,
                "持股变动": change_text,
                "报告期": report_date,
                "基金经理": clean_text(fund_manager),
                "表格类型": table_title,
                "基金名称": fund_name,
            }
            if _is_valid_holding_row(row_data):
                records.append(row_data)

    return pd.DataFrame(records, columns=PRIVATE_COLUMNS)


def parse_gudong_html(html_content: str, fund_manager: str, fund_name: str) -> pd.DataFrame:
    if BeautifulSoup is None:
        raise RuntimeError("未安装 beautifulsoup4")
    soup = BeautifulSoup(html_content, "html.parser")
    gdlists = soup.find("div", class_="gdlists")
    tables = gdlists.find_all("table") if gdlists else soup.find_all("table")

    records: List[Dict[str, object]] = []
    clean_mgr = clean_text(fund_manager)
    clean_fund = clean_text(fund_name)

    for table in tables:
        prev_h2 = table.find_previous("h2")
        table_title = clean_text(prev_h2.get_text().replace("·", "")) if prev_h2 else "未知表格"
        headers = _extract_table_headers(table)
        if _is_non_holding_table(headers, table_title):
            continue
        col_map = _map_header_indices(headers)

        for row in table.find_all("tr")[1:]:
            cells = row.find_all("td")
            if len(cells) < 5:
                continue

            stock_name, stock_code = "", ""
            sname_elem = row.find("td", class_="sname")
            if sname_elem:
                links = [clean_text(a.get_text()) for a in sname_elem.find_all("a") if clean_text(a.get_text())]
                if len(links) >= 2:
                    stock_name, stock_code = links[0], normalize_stock_code(links[1])
                elif len(links) == 1:
                    stock_name, stock_code = links[0], normalize_stock_code(links[0])
            else:
                ni, ci = col_map.get("stock_name", 0), col_map.get("stock_code", 1)
                if ni < len(cells):
                    stock_name = _extract_cell_text(cells[ni])
                if ci < len(cells):
                    stock_code = normalize_stock_code(_extract_cell_text(cells[ci]))

            cgsl = row.find("td", class_="cgsl") or (cells[col_map.get("shares", 2)] if len(cells) > 2 else None)
            ltbl = row.find("td", class_="ltbl") or (cells[col_map.get("ratio", 3)] if len(cells) > 3 else None)
            cgbd = row.find("td", class_="cgbd") or (cells[col_map.get("change", 4)] if len(cells) > 4 else None)
            ltdate = row.find("td", class_="ltdate") or (cells[col_map.get("report_date", 5)] if len(cells) > 5 else None)

            ratio_text = _extract_cell_text(ltbl)
            if ratio_text and not PERCENT_RE.match(ratio_text):
                ratio_text = ""

            row_data = {
                "股票": stock_name,
                "股票代码": stock_code,
                "持股数量(万股)": parse_float(_extract_cell_text(cgsl)),
                "占总股本比例": ratio_text or None,
                "持股变动": _extract_cell_text(cgbd),
                "报告期": _extract_cell_text(ltdate),
                "基金经理": clean_mgr,
                "表格类型": table_title,
                "基金名称": clean_fund,
            }
            if _is_valid_holding_row(row_data):
                records.append(row_data)

    return pd.DataFrame(records, columns=PRIVATE_COLUMNS)


def _find_next_page_url(html_content: str, current_url: str) -> Optional[str]:
    if BeautifulSoup is None:
        return None
    soup = BeautifulSoup(html_content, "html.parser")
    for link in soup.find_all("a", href=True):
        if clean_text(link.get_text()) in ("下一页", "下页", ">", "»"):
            href = link["href"].strip()
            if href and not href.startswith(("javascript:", "#")):
                next_url = urljoin(current_url, href)
                if next_url != current_url:
                    return next_url
    return None


def fetch_stock_name_mapping() -> Dict[str, str]:
    if ak is None:
        return {}
    try:
        df = ak.stock_info_a_code_name()
        if df is not None and {"code", "name"}.issubset(df.columns):
            return {normalize_stock_code(c): clean_text(n) for c, n in zip(df["code"], df["name"])}
    except Exception as exc:
        logging.warning("获取 A 股名称字典失败: %s", exc)
    return {}


def clean_and_deduplicate_private_df(
    df: pd.DataFrame,
    external_map: Optional[Dict[str, str]] = None,
) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=PRIVATE_COLUMNS)

    cleaned = df.copy()
    for col in ("股票", "占总股本比例", "持股变动", "报告期", "基金经理", "表格类型", "基金名称"):
        if col in cleaned.columns:
            cleaned[col] = cleaned[col].map(lambda x: clean_text(x) or None)

    cleaned["股票代码"] = cleaned["股票代码"].map(normalize_stock_code)
    cleaned["持股数量(万股)"] = cleaned["持股数量(万股)"].map(parse_float)

    valid_mask = (
        cleaned["股票代码"].str.match(r"^\d{6}$", na=False)
        & cleaned["持股数量(万股)"].notna()
        & (cleaned["持股数量(万股)"] > 0)
        & cleaned["报告期"].astype(str).str.match(r"^\d{4}-\d{2}-\d{2}$", na=False)
        & ~cleaned["持股变动"].astype(str).str.match(r"^\d{4}-\d{2}-\d{2}$", na=False)
    )
    cleaned = cleaned.loc[valid_mask].copy()
    if cleaned.empty:
        return pd.DataFrame(columns=PRIVATE_COLUMNS)

    is_num_name = cleaned["股票"].astype(str).str.match(r"^\d+$", na=True)
    internal_map = (
        cleaned.loc[~is_num_name, ["股票代码", "股票"]]
        .dropna()
        .drop_duplicates("股票代码")
        .set_index("股票代码")["股票"]
        .to_dict()
    )
    merged_map = dict(external_map or {})
    merged_map.update(internal_map)
    cleaned.loc[is_num_name, "股票"] = cleaned.loc[is_num_name, "股票代码"].map(merged_map).fillna(cleaned.loc[is_num_name, "股票"])

    cleaned["_has_ratio"] = cleaned["占总股本比例"].notna().astype(int)
    cleaned["_has_name"] = (~cleaned["股票"].astype(str).str.match(r"^\d+$", na=True)).astype(int)
    cleaned = cleaned.sort_values(["_has_ratio", "_has_name"], ascending=[False, False])

    dedup_keys = ["基金经理", "基金名称", "股票代码", "报告期", "持股数量(万股)"]
    source_agg = (
        cleaned.groupby(dedup_keys, dropna=False)["表格类型"]
        .agg(lambda s: " / ".join(dict.fromkeys(x for x in s if x)))
        .reset_index()
        .rename(columns={"表格类型": "_merged_type"})
    )

    deduped = cleaned.drop_duplicates(subset=dedup_keys, keep="first").drop(columns=["_has_ratio", "_has_name"])
    deduped = deduped.merge(source_agg, on=dedup_keys, how="left")
    deduped["表格类型"] = deduped["_merged_type"]
    deduped = deduped.drop(columns=["_merged_type"])

    return deduped[PRIVATE_COLUMNS].sort_values(["报告期", "基金经理", "持股数量(万股)"], ascending=[False, True, False]).reset_index(drop=True)


def crawl_private_funds(
    configs: Sequence[PrivateFundConfig],
    cookie: Optional[str] = None,
    max_pages: int = 1,
) -> pd.DataFrame:
    session = build_http_session(cookie=cookie)
    frames: List[pd.DataFrame] = []

    for cfg in configs:
        fund_names = list(cfg.funds)
        while len(fund_names) < len(cfg.codes):
            fund_names.append(f"{cfg.manager}产品{len(fund_names) + 1}")

        for code, fund_name in zip(cfg.codes, fund_names):
            url: Optional[str] = (
                f"http://www.tetegu.com/niusans/{code}"
                if cfg.page_type == "niusans"
                else f"http://www.tetegu.com/gudong/{code}.html"
            )
            visited: set[str] = set()
            page_idx = 0
            while url and url not in visited and page_idx < max_pages:
                visited.add(url)
                page_idx += 1
                try:
                    resp = session.get(url, timeout=15)
                    resp.raise_for_status()
                    if resp.encoding is None or resp.encoding.lower() == "iso-8859-1":
                        resp.encoding = resp.apparent_encoding or "utf-8"
                    html = resp.text
                    time.sleep(random.uniform(0.6, 1.4))
                except requests.RequestException as exc:
                    logging.warning("抓取私募 %s (%s) 失败: %s", cfg.manager, url, exc)
                    break

                try:
                    df_page = (parse_niusans_html(html, cfg.manager) if cfg.page_type == "niusans"
                               else parse_gudong_html(html, cfg.manager, fund_name))
                except (ValueError, IndexError, TypeError, AttributeError) as exc:
                    logging.warning("解析失败 %s %s", cfg.manager, type(exc).__name__)
                    break
                if df_page.empty:
                    logging.warning("无有效持仓 %s %s",cfg.manager,code)
                    break
                frames.append(df_page)
                url = _find_next_page_url(html, url) if page_idx < max_pages else None

    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=PRIVATE_COLUMNS)


def df_to_private_records(df: pd.DataFrame) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for row in df.to_dict(orient="records"):
        records.append({
            "fund_category": "私募/牛散",
            "stock_name": row["股票"],
            "stock_code": row["股票代码"],
            "shares": None if pd.isna(row["持股数量(万股)"]) else round(float(row["持股数量(万股)"]), 2),
            "ratio": None if pd.isna(row["占总股本比例"]) else row["占总股本比例"],
            "change": clean_text(row["持股变动"]) or "未披露",
            "report_date": row["报告期"],
            "manager": row["基金经理"],
            "table_type": row["表格类型"],
            "fund_name": row["基金名称"],
        })
    return records


def save_site_data(docs_data_dir: Path, config: Dict[str, Any], payload: Dict[str, Any]) -> None:
    docs_data_dir.mkdir(parents=True, exist_ok=True)
    (docs_data_dir / "managers.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (docs_data_dir / "holdings.json").write_text(
        json.dumps(payload, allow_nan=False, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    bootstrap_js = (
        "// Auto-generated offline fallback dataset\n"
        f"window.__FUND_TRACKER_CONFIG__ = {json.dumps(config, ensure_ascii=False, separators=(',', ':'))};\n"
        f"window.__FUND_TRACKER_DATA__ = {json.dumps(payload, allow_nan=False, ensure_ascii=False, separators=(',', ':'))};\n"
    )
    (docs_data_dir / "bootstrap.js").write_text(bootstrap_js, encoding="utf-8")
    logging.info("已生成前端数据文件: %s", docs_data_dir.resolve())


def previous(q):
    return f"{int(q[:4])-1}Q4" if q[-1]=="1" else q[:5]+str(int(q[-1])-1)


def tenure(manager, code):
    resp = requests.get(f"https://fundf10.eastmoney.com/jjjl_{code}.html", timeout=12)
    resp.raise_for_status()
    periods = []
    for row in BeautifulSoup(resp.content.decode("utf8"), "lxml").select("tr"):
        cells = row.select("td")
        if len(cells) == 5 and manager in [a.get_text(strip=True) for a in cells[2].select("a")]:
            periods.append((cells[0].get_text(strip=True), cells[1].get_text(strip=True)))
    if not periods:
        raise ValueError("任职记录未匹配")
    return lambda date: any(start <= date <= end for start,end in periods)


def merge_private(old, fresh, enabled):
    merged = {}
    names = {}
    for r in old + fresh:
        if r["manager"] not in enabled:
            continue
        r["fund_name"] = clean_text(r["fund_name"]).replace("－", "-")
        key = tuple(r[k] for k in ("manager","fund_name","stock_code","report_date"))
        if not re.fullmatch(r"[0-9]{6}",r["stock_code"]) or not r["fund_name"]:
            continue
        if clean_text(r["stock_name"]) and not r["stock_name"].isdigit() and r["stock_name"] != "名称待核":
            names[r["stock_code"]] = r["stock_name"]
        prior = merged.get(key)
        if prior and r["change"] == "未披露" and prior["shares"] == r["shares"]:
            r["change"] = prior["change"]
        merged[key] = r
    for r in merged.values():
        if not r["stock_name"] or r["stock_name"].isdigit() or r["stock_name"] == "名称待核":
            r["stock_name"] = names.get(r["stock_code"],"名称待核")
    return sorted(merged.values(), key=lambda r:(r["report_date"],r["manager"],r["fund_name"],r["stock_code"]), reverse=True)


def main() -> None:
    setup_logging()
    parser = argparse.ArgumentParser(description="基金持仓采集并构建 GitHub Pages 静态数据")
    parser.add_argument("--config", type=Path, default=Path("config/managers.json"))
    parser.add_argument("--docs-data-dir", type=Path, default=Path("docs/data"))
    parser.add_argument("--mode", choices=("all", "public", "private", "build-from-excel"), default="all")
    parser.add_argument("--input-excel", type=Path, help="mode=build-from-excel 时的历史私募 Excel")
    parser.add_argument("--cookie", default=os.getenv("TETEGU_COOKIE"))
    parser.add_argument("--no-enrich-names", action="store_true")
    args = parser.parse_args()

    config = json.loads(args.config.read_text(encoding="utf-8"))
    settings = config.get("settings", {})

    # 读取已有数据，支持增量只刷新 public 或 private 而不丢弃另一侧数据
    existing_path = args.docs_data_dir / "holdings.json"
    existing_payload: Dict[str, Any] = {}
    if existing_path.exists():
        try:
            existing_payload = json.loads(existing_path.read_text(encoding="utf-8"))
        except Exception:
            existing_payload = {}

    private_records: List[Dict[str, Any]] = existing_payload.get("private_holdings", [])
    public_records: List[Dict[str, Any]] = existing_payload.get("public_holdings", [])
    public_changes: List[Dict[str, Any]] = existing_payload.get("public_changes", [])

    if args.mode == "build-from-excel":
        if not args.input_excel or not args.input_excel.exists():
            raise SystemExit("build-from-excel 模式需要提供有效的 --input-excel 路径")
        raw_df = pd.read_excel(args.input_excel, dtype={"股票代码": str, "股票": str})
        ext_map = {} if args.no_enrich_names else fetch_stock_name_mapping()
        clean_df = clean_and_deduplicate_private_df(raw_df, external_map=ext_map)
        private_records = df_to_private_records(clean_df)
    else:
        if args.mode in ("all", "public"):
            collector = PublicFundCollector()
            hold_years = settings.get("hold_years", ["2026", "2025"])
            s1 = settings.get("compare_s1", "2026Q1")
            s2 = settings.get("compare_s2", "2026Q2")
            if hold_years == ["auto"]:
                year = int(now_beijing_str()[:4])
                hold_years = [str(year-1), str(year)]
            top_n = int(settings.get("top_n", 10))
            new_pub_holdings: List[Dict[str, Any]] = []
            new_pub_changes: List[Dict[str, Any]] = []

            for item in config.get("public_funds", []):
                if not item.get("enabled", True):
                    continue
                mgr = item["manager"]
                for code in item.get("codes", []):
                    logging.info("抓取公募: %s (%s)", mgr, code)
                    old = [r for r in public_records if (r["manager"],r["fund_code"]) == (mgr,code)]
                    changes = [r for r in public_changes if (r["manager"],r["fund_code"]) == (mgr,code)]
                    try:
                        active = tenure(mgr,code)
                        rows = [r for r in collector.get_top_holdings(mgr,code,hold_years,top_n) if active(r["report_date"])]
                        if not rows:
                            raise ValueError("无任职期持仓")
                        periods = {r["quarter"] for r in rows}
                        rows.extend(r for r in old if r["quarter"] not in periods and r["quarter"][:4] in hold_years and active(r["report_date"]))
                        end = max(r["quarter"] for r in rows) if s2 == "auto" else s2
                        start = previous(end) if s1 == "auto" else s1
                        if start in periods and end in periods:
                            changes = collector.get_holding_changes(mgr,code,start,end)
                        elif not changes or changes[0]["s2"] != end:
                            changes = []
                        old = rows
                    except Exception as exc:
                        logging.warning("保留历史 %s(%s): %s", mgr, code, exc)
                    new_pub_holdings.extend(old)
                    new_pub_changes.extend(changes)
            public_records = new_pub_holdings
            public_changes = new_pub_changes

        if args.mode in ("all", "private"):
            private_cfgs = [
                PrivateFundConfig(
                    manager=item["manager"],
                    codes=tuple(item.get("codes", [])),
                    page_type=item.get("type", "niusans"),
                    funds=tuple(item.get("funds", [])),
                )
                for item in config.get("private_funds", [])
                if item.get("enabled", True)
            ]
            raw_priv = crawl_private_funds(
                private_cfgs,
                cookie=args.cookie,
                max_pages=int(settings.get("max_pages", 1)),
            )
            fresh = []
            if not raw_priv.empty:
                ext_map = {} if args.no_enrich_names else fetch_stock_name_mapping()
                clean_priv = clean_and_deduplicate_private_df(raw_priv, external_map=ext_map)
                if not clean_priv.empty:
                    fresh = df_to_private_records(clean_priv)
            else:
                logging.warning("本次私募采集为空（可能受站点网络或反爬影响），保留历史私募快照")

            private_records = merge_private(private_records, fresh, {x.manager for x in private_cfgs})
            if fresh and not args.no_enrich_names:
                missing = sorted({r["stock_code"] for r in private_records if r["stock_name"] == "名称待核"})
                for code in missing:
                    try:
                        res = requests.get(f"http://www.tetegu.com/gupiao/{code}.html",timeout=6)
                        res.raise_for_status()
                        title = BeautifulSoup(res.content,"lxml").title
                        match = re.match(r"^([^<>]{1,24}?)股票-",title.get_text(strip=True) if title else "")
                        if match:
                            for row in private_records:
                                if row["stock_code"] == code:
                                    row["stock_name"] = match[1]
                        time.sleep(.4)
                    except requests.RequestException:
                        logging.warning("名称待核 %s",code)
            logging.info("私募原始 %d 清洗 %d 合并 %d", len(raw_priv),len(fresh),len(private_records))

    all_dates = [r["report_date"] for r in private_records + public_records if r.get("report_date")]
    payload = {
        "meta": {
            "updated_at": now_beijing_str(),
            "source_note": "由 scripts/fetch_and_build.py 自动生成（支持公募 akshare + 私募去重清洗）",
            "private_count": len(private_records),
            "public_count": len(public_records),
            "public_change_count": len(public_changes),
            "latest_report_date": max(all_dates) if all_dates else "",
            "compare_s1": settings.get("compare_s1", "2026Q1"),
            "compare_s2": settings.get("compare_s2", "2026Q2"),
        },
        "private_holdings": private_records,
        "public_holdings": public_records,
        "public_changes": public_changes,
    }
    if existing_payload.get("meta"):
        stamp = payload["meta"]["updated_at"]
        payload["meta"]["updated_at"] = existing_payload["meta"]["updated_at"]
        if payload != existing_payload:
            payload["meta"]["updated_at"] = stamp
    save_site_data(args.docs_data_dir, config, payload)


if __name__ == "__main__":
    main()
