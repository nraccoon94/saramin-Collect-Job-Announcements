"""사람인 오픈API(채용공고 검색 job-search)에서 상하수도·정수시설 관련 채용공고를 모아
data/latest.md, data/latest.json, data/status.json, data/seen.json 으로 저장합니다.

- 인증키(access-key)는 GitHub 저장소 Secrets 의 SARAMIN_ACCESS_KEY 에서 읽습니다
  (화면·파일에 절대 출력하지 않음).
- 검색어마다 최신 등록순으로 읽고, 최근 DAYS 일 안에 등록된 공고만 모읍니다.
- Python 표준 라이브러리만 씁니다.
"""
import datetime
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://oapi.saramin.co.kr/job-search"
KEY = os.environ.get("SARAMIN_ACCESS_KEY", "").strip()
ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
KST = datetime.timezone(datetime.timedelta(hours=9))
NOW = datetime.datetime.now(KST)
TODAY = NOW.date()

# ── 설정 (여기만 고치면 됩니다) ─────────────────────────────
DAYS = 30          # 최근 며칠 안에 등록된 공고를 볼지
COUNT = 110        # 한 번에 받을 건수 (사람인 최대 110)
CALL_LIMIT = 500   # 하루 호출 한도. 검색 결과가 끝날 때까지 읽되 이 횟수를 넘기지 않음

# 사람인에 보낼 검색어 (회사명·제목·직무·본문에서 찾음). 하나당 1~3회 호출.
SEARCH_KW = ["상수도", "하수도", "상하수도", "정수장", "정수시설", "취수장", "배수지", "가압장",
             "하수처리", "하수처리장", "물재생", "수처리", "수질", "상수관망", "관망", "폐수처리"]

# 제목·키워드·직무명에 이 말이 있으면 '상하수도 관련'으로 봄 (없으면 '확인 필요')
WATER_KW = ["상수도", "하수도", "상하수도", "정수", "취수", "배수지", "가압장", "하수", "물재생",
            "맑은물", "수질", "수처리", "상수관", "관망", "수도사업", "수도시설", "폐수", "오수",
            "환경기초시설", "아리수"]
# 우연히 위 말이 들어간 낱말 (판정 전에 지움)
WATER_FALSE = ["정수기", "수도권", "시설물관리", "기록물관리", "정수기렌탈"]

# 제목에 이 말이 있으면 제외 (사용자 요청 + 원하지 않는 업무)
EXCLUDE_KW = ["검침", "계량기", "요금", "민원", "상담", "콜센터", "고객관리", "텔레마케",
              "조리", "구내식당", "급식",
              "영업", "정수기", "렌탈",
              "합격", "발표", "면접", "시험일정", "시험장소"]

# 대상 지역 (사람인 근무지역 이름의 첫 낱말 기준)
AREA = ["서울", "경기", "인천", "광주", "전남", "전북", "대전", "세종", "충북", "충남"]
# ────────────────────────────────────────────────────────────


def redact(s):
    s = str(s)
    for k in (KEY, urllib.parse.quote(KEY, safe="")):
        if k:
            s = s.replace(k, "***")
    return s[:300]


class Fatal(RuntimeError):
    """다시 해도 안 되는 오류 (인증키·요청값·한도 초과)"""


def call(params, timeout=60):
    q = urllib.parse.urlencode(params)
    url = f"{BASE}?access-key={urllib.parse.quote(KEY, safe='')}&{q}"
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json",
                                                       "User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                txt = r.read().decode("utf-8", "replace")
            data = json.loads(txt)
            if "jobs" not in data:
                code = data.get("code", "?")
                hint = {1: "인증키 없음", 2: "인증키가 잘못됨(아직 승인 전일 수 있음)", 3: "요청 값 오류",
                        4: "하루 호출 한도 초과", 99: "기타 오류"}.get(code, "")
                msg = f"사람인 API 오류 코드 {code} {hint}: {data.get('message', '')}"
                if code in (1, 2, 3, 4):
                    raise Fatal(redact(msg))
                raise RuntimeError(msg)
            jobs = data["jobs"]
            return int(str(jobs.get("total", "0")) or 0), jobs.get("job", []) or []
        except Fatal:
            raise
        except urllib.error.HTTPError as e:
            last = RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')}")
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(4 * (attempt + 1))
    raise RuntimeError(redact(last))


def name_of(obj):
    """{'code':..,'name':..} 이든 문자열이든 이름만 꺼냄"""
    if isinstance(obj, dict):
        return html.unescape(str(obj.get("name", "") or ""))
    return html.unescape(str(obj or ""))


def ts_date(ts):
    try:
        return datetime.datetime.fromtimestamp(int(ts), KST).date()
    except Exception:  # noqa: BLE001
        return None


def regions_of(loc_name):
    """'서울 &gt; 강남구,경기 &gt; 수원시' → ['서울 강남구', '경기 수원시']"""
    out = []
    for part in re.split(r",", html.unescape(loc_name or "")):
        part = re.sub(r"\s*>\s*", " ", part).strip()
        if part:
            out.append(part)
    return out


def main():
    os.makedirs(DATA, exist_ok=True)
    status = {"실행시각": NOW.strftime("%Y-%m-%d %H:%M KST"), "검색어별": {}, "호출수": 0, "오류": []}
    if not KEY:
        status["오류"].append("SARAMIN_ACCESS_KEY 비밀값이 없음 (저장소 Settings > Secrets 확인)")
        json.dump(status, open(os.path.join(DATA, "status.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        write_md(status, [], [], first_run=False)
        print("인증키 없음")
        return 1

    cutoff = TODAY - datetime.timedelta(days=DAYS)
    published_min = int(datetime.datetime.combine(cutoff, datetime.time(), KST).timestamp())
    raw = {}
    stop = False
    for i, kw in enumerate(SEARCH_KW):
        if stop:
            status["검색어별"][kw] = "건너뜀 (앞선 오류로 중단)"
            continue
        got, total = 0, 0
        try:
            # 뒤에 남은 검색어마다 최소 1회는 남겨 두고, 나머지 한도 안에서 결과가 끝날 때까지 읽음
            pages = CALL_LIMIT - status["호출수"] - (len(SEARCH_KW) - i - 1)
            if pages < 1:
                status["검색어별"][kw] = "건너뜀 (하루 호출 한도 소진)"
                continue
            for page in range(pages):
                total, items = call({"keywords": kw, "published_min": published_min, "sort": "pd",
                                     "count": COUNT, "start": page})
                status["호출수"] += 1
                for it in items:
                    if it.get("id"):
                        it.setdefault("_kw", kw)
                        raw.setdefault(str(it["id"]), it)
                got += len(items)
                if len(items) < COUNT or got >= total:
                    break
            status["검색어별"][kw] = f"전체 {total}건 중 {got}건 읽음" + ("" if got >= total else " (한도로 일부만)")
        except Exception as e:  # noqa: BLE001
            status["검색어별"][kw] = "실패"
            status["오류"].append(f"{kw}: {redact(e)}")
            if isinstance(e, Fatal):
                stop = True   # 인증키 문제·한도 초과면 나머지 검색어도 실패하므로 멈춤

    try:
        prev_seen = set(json.load(open(os.path.join(DATA, "seen.json"), encoding="utf-8")))
    except Exception:  # noqa: BLE001
        prev_seen = set()
    first_run = not prev_seen

    water, check = [], []
    for jid, it in raw.items():
        pos = it.get("position", {}) or {}
        title = html.unescape(pos.get("title", "") or "")
        if str(it.get("active", "1")) == "0":
            continue
        reg = ts_date(it.get("posting-timestamp"))
        end = ts_date(it.get("expiration-timestamp"))
        close_type = str((it.get("close-type") or {}).get("code", ""))
        close_name = name_of(it.get("close-type"))
        if reg and reg < cutoff:
            continue
        if close_type == "1" and end and end < TODAY:
            continue
        if any(x in title for x in EXCLUDE_KW):
            continue
        locs = regions_of(name_of(pos.get("location")))
        in_area = [l for l in locs if l.split(" ")[0] in AREA]
        if not in_area:
            continue
        company = name_of((it.get("company", {}) or {}).get("detail"))
        job_names = " ".join(name_of(pos.get(k)) for k in ("job-mid-code", "job-code", "industry"))
        keyword = html.unescape(str(it.get("keyword", "") or ""))
        row = {
            "id": jid, "회사": company, "지역": ", ".join(in_area[:3]) + (" 외" if len(in_area) > 3 else ""),
            "제목": title, "고용형태": name_of(pos.get("job-type")),
            "경력": name_of(pos.get("experience-level")),
            "등록일": reg.strftime("%Y%m%d") if reg else "",
            "마감일": end.strftime("%Y%m%d") if (end and close_type == "1") else "",
            "마감형태": close_name, "직무": job_names.strip(), "키워드": keyword,
            "검색어": it.get("_kw", ""),
            "신규": (not first_run) and ("R" + jid) not in prev_seen,
            "링크": it.get("url", "") or f"https://www.saramin.co.kr/zf_user/jobs/relay/view?rec_idx={jid}",
        }
        hay = f"{title} {keyword} {job_names}"
        for w in WATER_FALSE:
            hay = hay.replace(w, "")
        if any(k in hay for k in WATER_KW):
            water.append(row)
        else:
            check.append(row)   # 검색어가 본문 등에만 있는 공고

    for lst in (water, check):
        lst.sort(key=lambda r: (not r["신규"], r["마감일"] or "99999999"))

    json.dump(sorted(prev_seen | {"R" + k for k in raw}), open(os.path.join(DATA, "seen.json"), "w", encoding="utf-8"))
    json.dump({"기준일": TODAY.strftime("%Y%m%d"), "상하수도_관련": water, "확인_필요": check},
              open(os.path.join(DATA, "latest.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    status["결과"] = {"읽은 공고": len(raw), "상하수도 관련": len(water), "확인 필요": len(check)}
    json.dump(status, open(os.path.join(DATA, "status.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    write_md(status, water, check, first_run)
    status["남은 호출"] = CALL_LIMIT - status["호출수"]
    json.dump(status, open(os.path.join(DATA, "status.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps({"호출수": status["호출수"], **status["결과"]}, ensure_ascii=False))
    return 0


def write_md(status, water, check, first_run):
    def fmt(d):
        return f"{d[:4]}-{d[4:6]}-{d[6:]}" if d else ""

    lines = [f"# 사람인 API 수집 결과 ({status['실행시각']})", "",
             f"- 대상: 최근 {DAYS}일 등록, 접수 마감 전, " + "·".join(AREA),
             f"- 상하수도 관련 {len(water)}건 / 확인 필요 {len(check)}건"
             + (" (첫 실행이라 '신규' 표시 없음)" if first_run else ""), ""]
    if status["오류"]:
        lines += ["## 수집 오류", ""] + [f"- {e}" for e in status["오류"]] + [""]
    for head, lst in (("## 상하수도 관련 (제목·키워드·직무 기준)", water),
                      ("## 확인 필요 (검색어가 본문 등에만 있음)", check)):
        lines += [head, "",
                  "| 신규 | 회사 | 지역 | 제목 | 고용형태 | 경력 | 등록일 | 마감일 | 링크 |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for r in lst:
            t = r["제목"].replace("|", "/")
            end = fmt(r["마감일"]) or (r["마감형태"] or "미확인")
            lines.append(f"| {'신규' if r['신규'] else ''} | {r['회사'].replace('|', '/')} | {r['지역']} | {t} | "
                         f"{r['고용형태']} | {r['경력']} | {fmt(r['등록일'])} | {end} | {r['링크']} |")
        lines.append("")
    lines += ["---", 'Powered by <a href="http://www.saramin.co.kr" target="_blank">취업 사람인</a>', ""]
    open(os.path.join(DATA, "latest.md"), "w", encoding="utf-8").write("\n".join(lines))


if __name__ == "__main__":
    sys.exit(main())
