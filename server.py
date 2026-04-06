"""
KIS Open API 중계 서버 (Render 클라우드 배포용)
"""
import os
import time
import threading
import requests
from flask import Flask, jsonify, request
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

KIS_BASE = "https://openapi.koreainvestment.com:9443"
_token_cache = {}


# ── 슬립 방지: 자기 자신에게 14분마다 핑
def keep_alive():
    url = os.environ.get('RENDER_EXTERNAL_URL', '')
    if not url:
        return
    while True:
        time.sleep(14 * 60)
        try:
            requests.get(f"{url}/health", timeout=10)
            print("[KeepAlive] ping sent")
        except Exception as e:
            print(f"[KeepAlive] failed: {e}")

threading.Thread(target=keep_alive, daemon=True).start()


# ── 토큰 발급
def get_token(appkey: str, appsecret: str):
    cached = _token_cache.get(appkey)
    if cached and time.time() < cached["expires_at"]:
        return cached["token"]
    try:
        res = requests.post(
            f"{KIS_BASE}/oauth2/tokenP",
            headers={"content-type": "application/json"},
            json={"grant_type": "client_credentials", "appkey": appkey, "appsecret": appsecret},
            timeout=10,
        )
        data = res.json()
        token = data.get("access_token")
        if token:
            _token_cache[appkey] = {
                "token": token,
                "expires_at": time.time() + data.get("expires_in", 86400) - 60,
            }
        return token
    except Exception:
        return None


def kis_headers(appkey, appsecret, tr_id, token):
    return {
        "content-type": "application/json; charset=utf-8",
        "authorization": f"Bearer {token}",
        "appkey": appkey,
        "appsecret": appsecret,
        "tr_id": tr_id,
    }


# ── 엔드포인트
@app.route("/health")
def health():
    return jsonify({"status": "ok"})


@app.route("/token", methods=["POST"])
def issue_token():
    body = request.json or {}
    appkey = body.get("appkey", "")
    appsecret = body.get("appsecret", "")
    if not appkey or not appsecret:
        return jsonify({"error": "appkey, appsecret 필수"}), 400
    token = get_token(appkey, appsecret)
    if not token:
        return jsonify({"error": "토큰 발급 실패"}), 401
    return jsonify({"access_token": token, "ok": True})


@app.route("/price/daily")
def daily_price():
    appkey    = request.args.get("appkey", "")
    appsecret = request.args.get("appsecret", "")
    ticker    = request.args.get("ticker", "")
    start     = request.args.get("start", "")
    end       = request.args.get("end", "")

    if not all([appkey, appsecret, ticker, start, end]):
        return jsonify({"error": "파라미터 부족"}), 400

    token = get_token(appkey, appsecret)
    if not token:
        return jsonify({"error": "토큰 발급 실패"}), 401

    from datetime import datetime, timedelta
    all_rows = []
    cur_end = datetime.strptime(end, "%Y-%m-%d")
    start_dt = datetime.strptime(start, "%Y-%m-%d")
    iterations = 0

    while cur_end >= start_dt and iterations < 30:
        iterations += 1
        chunk_end = cur_end.strftime("%Y%m%d")
        cur_start = max(cur_end - timedelta(days=130), start_dt)
        chunk_start = cur_start.strftime("%Y%m%d")

        try:
            res = requests.get(
                f"{KIS_BASE}/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice",
                headers=kis_headers(appkey, appsecret, "FHKST03010100", token),
                params={
                    "FID_COND_MRKT_DIV_CODE": "J",
                    "FID_INPUT_ISCD": ticker,
                    "FID_INPUT_DATE_1": chunk_start,
                    "FID_INPUT_DATE_2": chunk_end,
                    "FID_PERIOD_DIV_CODE": "D",
                    "FID_ORG_ADJ_PRC": "1",
                },
                timeout=10,
            )
            data = res.json()
            if data.get("rt_cd") != "0":
                break
            rows = data.get("output2") or []
            all_rows.extend(rows)
            if len(rows) < 5:
                break
        except Exception as e:
            return jsonify({"error": str(e)}), 500

        cur_end = cur_start - timedelta(days=1)
        time.sleep(0.05)

    if not all_rows:
        return jsonify({"error": "데이터 없음", "rows": []}), 404

    all_rows.sort(key=lambda r: r.get("stck_bsop_date", ""))
    result = []
    for r in all_rows:
        d = r.get("stck_bsop_date", "")
        if not d:
            continue
        result.append({
            "date":   f"{d[:4]}-{d[4:6]}-{d[6:]}",
            "open":   int(r.get("stck_oprc", 0) or 0),
            "high":   int(r.get("stck_hgpr", 0) or 0),
            "low":    int(r.get("stck_lwpr", 0) or 0),
            "close":  int(r.get("stck_clpr", 0) or 0),
            "volume": int(r.get("acml_vol", 0) or 0),
        })

    return jsonify({"ticker": ticker, "currency": "KRW", "rows": result})


@app.route("/price/current")
def current_price():
    appkey    = request.args.get("appkey", "")
    appsecret = request.args.get("appsecret", "")
    ticker    = request.args.get("ticker", "")

    if not all([appkey, appsecret, ticker]):
        return jsonify({"error": "파라미터 부족"}), 400

    token = get_token(appkey, appsecret)
    if not token:
        return jsonify({"error": "토큰 발급 실패"}), 401

    try:
        res = requests.get(
            f"{KIS_BASE}/uapi/domestic-stock/v1/quotations/inquire-price",
            headers=kis_headers(appkey, appsecret, "FHKST01010100", token),
            params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": ticker},
            timeout=10,
        )
        data = res.json()
        if data.get("rt_cd") != "0":
            return jsonify({"error": data.get("msg1", "조회 실패")}), 400
        output = data.get("output", {})
        return jsonify({
            "ticker":     ticker,
            "price":      int(output.get("stck_prpr", 0) or 0),
            "open":       int(output.get("stck_oprc", 0) or 0),
            "high":       int(output.get("stck_hgpr", 0) or 0),
            "low":        int(output.get("stck_lwpr", 0) or 0),
            "volume":     int(output.get("acml_vol", 0) or 0),
            "change":     int(output.get("prdy_vrss", 0) or 0),
            "change_pct": float(output.get("prdy_ctrt", 0) or 0),
            "per":        float(output.get("per", 0) or 0),
            "pbr":        float(output.get("pbr", 0) or 0),
            "currency":   "KRW",
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    app.run(host="0.0.0.0", port=port)
