"""Aggregate newly disclosed quarterly signals. State and credentials stay off Git."""
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

HOME = Path.home() / ".config/fund-tracker"
API = "https://open.feishu.cn/open-apis/"


def events(data, cut):
    quarters = ("03-31", "06-30", "09-30", "12-31")
    private = data["private_holdings"]
    history = {(r["manager"], r["fund_name"], r["stock_code"], r["report_date"]): r["shares"] for r in private}
    out = {}
    for r in data["public_changes"] + private:
        date = r["report_date"]
        if date[5:] not in quarters:
            continue
        i = quarters.index(date[5:])
        prev = str(int(date[:4]) - (i == 0)) + "-" + quarters[i-1]
        manager, code = r["manager"], r["stock_code"]
        if "fund_code" in r:
            if r["s1"] != prev[:4] + "Q" + str(i or 4) or r["s2"] != date[:4] + "Q" + str(i+1):
                continue
            old = r["s1_shares"]
        else:
            old = history.get((manager, r["fund_name"], code, prev))
        shares = r["shares"]
        if r["change"] in ("新进", "新进披露") and shares and not old:
            label = r["change"]
        elif old and shares is not None and shares <= old * (1 - cut/100):
            label = f"减持 {(1-shares/old):.1%}"
        else:
            continue
        key = "|".join([date, manager, r.get("fund_code") or r["fund_name"], code, label[:2]])
        out[key] = f'{date} {manager} {r["stock_name"]}({code}) {label}'
    return out


def send(cfg, lines, digest):
    src = Path(cfg["source"]).read_text()
    auth = {k: re.search('(?m)^'+k+r'''\s*=\s*["']([^"']+)''', src)[1] for k in ("app_id", "app_secret")}
    token = requests.post(API+"auth/v3/tenant_access_token/internal", json=auth, timeout=12).json()["tenant_access_token"]
    msg = "\n".join([f"基金持仓更新 · {len(lines)} 项（相同提示合并）", *lines[:20],
                     "新进披露不代表首次买入。详情见 https://lexiaoyao.github.io/fund-tracker/"])
    result = requests.post(API+"im/v1/messages?receive_id_type=chat_id",
        headers={"Authorization": "Bearer "+token}, timeout=15,
        json={"receive_id":cfg["chat_id"], "uuid":digest, "msg_type":"text",
              "content":json.dumps({"text":msg}, ensure_ascii=False)}).json()
    if result.get("code") != 0 or not result.get("data", {}).get("message_id"):
        raise RuntimeError(f"Feishu error {result.get('code')}")


def main():
    config = HOME / "notify.json"
    if not config.exists():
        return
    cfg = json.loads(config.read_text())
    state = HOME / "seen.json"
    data = json.loads(Path("docs/data/holdings.json").read_text())
    signals = events(data, cfg["cut_pct"])
    seen = set(json.loads(state.read_text())) if state.exists() else set(signals)
    since = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=150)).date().isoformat()
    keys = sorted((k for k in signals if k not in seen and k[:10] >= since), reverse=True)
    if keys:
        send(cfg, list(dict.fromkeys(signals[k] for k in keys)), hashlib.sha256(json.dumps(keys).encode()).hexdigest()[:32])
    print("Feishu baseline" if not state.exists() else "Feishu new signals", len(keys))
    temp = state.with_suffix(".tmp")
    temp.write_text(json.dumps(sorted(seen.union(signals))))
    temp.replace(state)


if __name__ == "__main__":
    main()
