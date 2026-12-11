#!/usr/bin/env python3
"""LINE 禮物新客查詢 - 每天早上抓新客頁，傳到 Telegram。

資料來源（不用登入，公開抓得到）：
  https://giftshop-tw.line.me/promotion/new-buyer/_payload.json
裡面有：
  - info.specificUserFirstPurchaseProducts : 1 元體驗品清單
  - info.firstPurchaseCouponPolicyDetail.policy : 新客優惠券
    issuedCount / maxIssueCount / issuePeriod / validPeriod /
    benefit.discountAmount / useLimitation.minimumOrderSaleAmount /
    issueLimitation.limitPerId / collectionId
  - conditionProducts 數量 = 適用商品數（708 個那個數字）

庫存怎麼來（2026-12-11 實測修正）：
  新客頁的 _payload.json 本身沒有「剩餘 / 總量 / 已售」，
  但每個商品自己的公開頁面有：
    https://giftshop-tw.line.me/products/<id>/_payload.json
  裡面 detailProduct.stockQuantity 就是剩餘張數（不用登入），
  總量在文案 sellerSpecialComment / description 的「限量 X,XXX 份」，
  已售 = 總量 - 剩餘。抓不到時才顯示未公開。
  驗證：322609975 在 2026-12-11 約 14:11 剩餘 4,561、總量 9,400、已售 4,839；
  322609983（麥當勞）剩餘 2,500、總量 2,500、已售 0。

用法（GitHub Actions）：
  Secrets: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
  本機測試只印訊息不傳送：
    DRY_RUN=1 python3 main.py
"""
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone, timedelta

PAYLOAD_URL = "https://giftshop-tw.line.me/promotion/new-buyer/_payload.json"
PROMOTION_URL = "https://giftshop-tw.line.me/promotion/new-buyer"
TAIPEI = timezone(timedelta(hours=8))
HEADERS = {"User-Agent": "Mozilla/5.0"}

STATUS_MAP = {
    "SALE": "販售中",
    "COMING_SOON": "COMING SOON / 未開賣",
    "SOLDOUT": "已售完",
    "SOLD_OUT": "已售完",
    "END": "已結束",
}


def fmt_ts(ms):
    if not ms:
        return ""
    return datetime.fromtimestamp(ms / 1000, tz=TAIPEI).strftime("%Y-%m-%d %H:%M")


def resolve(payload, x):
    """Nuxt payload 解法：數字是 payload 陣列的 index，查一次就好。
    查到的若是字串/數字/布林/None，那就是字面值，不要再當 index 查一次，
    否則小數字（例如 issuedCount 184）會被誤解成 payload[184]。
    """
    if isinstance(x, int) and not isinstance(x, bool):
        if x < 0 or x >= len(payload):
            return x
        v = payload[x]
        return resolve(payload, v) if isinstance(v, (list, dict)) else v
    if isinstance(x, list):
        return [resolve(payload, v) for v in x]
    if isinstance(x, dict):
        return {k: resolve(payload, v) for k, v in x.items()}
    return x


def fetch_payload():
    req = urllib.request.Request(PAYLOAD_URL, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fetch_product_stock(product_id):
    """回傳 (剩餘, 總量, 已售)，抓不到回 (None, None, None)。
    剩餘：商品頁 _payload.json 的 detailProduct.stockQuantity
    總量：文案裡的「限量 X,XXX 份」
    已售：總量 - 剩餘
    """
    try:
        url = f"https://giftshop-tw.line.me/products/{product_id}/_payload.json"
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=30) as r:
            payload = json.load(r)
        entry = None
        for item in payload:
            if isinstance(item, dict):
                for k in item:
                    if "productEnd" in k:
                        entry = resolve(payload, item[k])
                        break
            if entry:
                break
        if not entry:
            return (None, None, None)
        prod = entry["productEnd"]["result"]["detailProduct"]
        remaining = prod.get("stockQuantity")
        text = (prod.get("sellerSpecialComment") or "") + "\n" + (prod.get("description") or "")
        m = re.search(r"限量\s*([\d,]+)\s*份", text)
        total = int(m.group(1).replace(",", "")) if m else None
        sold = (total - remaining) if (total is not None and remaining is not None) else None
        return (remaining, total, sold)
    except Exception:
        return (None, None, None)


def build_message():
    payload = fetch_payload()
    entry = None
    for item in payload:
        if isinstance(item, dict):
            for k in item:
                if k.startswith("0_/promotion/new-buyer"):
                    entry = resolve(payload, item[k])
                    break
        if entry:
            break
    if not entry:
        raise RuntimeError("找不到 promotion/new-buyer 的 payload 資料")

    info = entry["info"]
    products = info.get("specificUserFirstPurchaseProducts") or []
    detail = info.get("firstPurchaseCouponPolicyDetail") or {}
    policy = detail.get("policy") or {}
    conditions = detail.get("conditionProducts") or []

    now = datetime.now(TAIPEI).strftime("%Y-%m-%d %H:%M")
    lines = [f"LINE禮物新客查詢 {now}", ""]

    lines.append("1元體驗品：")
    if not products:
        lines.append("（今天沒有 1 元體驗品）")
    for i, p in enumerate(products, 1):
        status = STATUS_MAP.get(p.get("productStatusType"), p.get("productStatusType") or "")
        lines.append(f"{i}. {p.get('productName')}")
        lines.append(f"   商品代號：{p.get('id')}")
        lines.append(f"   原價 ${p.get('salePrice')} → 1元價 ${p.get('discountPrice')}")
        if status:
            lines.append(f"   狀態：{status}")
        remaining, total, sold = fetch_product_stock(p.get("id"))
        if remaining is not None and total is not None:
            lines.append(f"   剩餘 / 總量 / 已售：{remaining} / {total} / {sold}")
        elif remaining is not None:
            lines.append(f"   剩餘：{remaining}（總量未公開）")
        else:
            lines.append("   剩餘 / 總量 / 已售：未公開")
        lines.append(f"   連結：https://giftshop-tw.line.me/products/{p.get('id')}")
        lines.append("")
    lines.append("新客優惠券：")
    if policy:
        issued = policy.get("issuedCount") or 0
        max_count = (policy.get("issueLimitation") or {}).get("maxIssueCount") or 0
        benefit = policy.get("benefit") or {}
        use_lim = policy.get("useLimitation") or {}
        issue_lim = policy.get("issueLimitation") or {}
        lines.append(f"   {policy.get('title')}")
        lines.append(
            f"   優惠：折 ${benefit.get('discountAmount')}，"
            f"滿 ${use_lim.get('minimumOrderSaleAmount')} 可用，"
            f"每人限領 {issue_lim.get('limitPerId')} 張"
        )
        lines.append(
            f"   領取期間：{fmt_ts((policy.get('issuePeriod') or {}).get('startTimestamp'))} "
            f"~ {fmt_ts((policy.get('issuePeriod') or {}).get('endTimestamp'))}"
        )
        lines.append(
            f"   使用期間：{fmt_ts((policy.get('validPeriod') or {}).get('startTimestamp'))} "
            f"~ {fmt_ts((policy.get('validPeriod') or {}).get('endTimestamp'))}"
        )
        lines.append(f"   已領 {issued} / 總量 {max_count} / 剩餘 {max_count - issued}")
        lines.append(f"   適用商品數：{len(conditions)} 個")
        lines.append(f"   領券連結：{PROMOTION_URL}")
        if policy.get("collectionId"):
            lines.append(
                f"   適用商品集：https://giftshop-tw.line.me/collections/coupon/{policy.get('collectionId')}"
            )
    else:
        lines.append("（今天沒有新客優惠券）")
    return "\n".join(lines).strip() + "\n"


def send_telegram(text):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    body = json.dumps(
        {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    ).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        result = json.load(r)
    if not result.get("ok"):
        raise RuntimeError(f"Telegram 傳送失敗：{result}")


def main():
    text = build_message()
    if os.environ.get("DRY_RUN") == "1":
        print(text)
        return 0
    if not os.environ.get("TELEGRAM_BOT_TOKEN") or not os.environ.get("TELEGRAM_CHAT_ID"):
        print("缺少 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID", file=sys.stderr)
        print(text)
        return 1
    send_telegram(text)
    print("已傳送到 Telegram")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
