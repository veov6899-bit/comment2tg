"""
GitHub Actions-ийн "гинж": ажиллагаа бүр дуусахдаа ДАРААГИЙНХАА ажиллагааг өөрөө асаана.

Токен, cron-job.org хэрэггүй: GitHub-ийн өөрийн GITHUB_TOKEN-оор workflow_dispatch хийдэг
(GitHub үүнийг зөвшөөрдөг цорын ганц "өөрийгөө асаах" арга). Зөвхөн Python-ы стандарт сан.

    python .github/chain.py check   -> энэ ажиллагаа сэтгэгдэл дамжуулах уу (go=true/false)
    python .github/chain.py next    -> дараагийн ажиллагааг асаана (аль хэдийн байвал асаахгүй)

Хамгаалалтууд:
  * Цагийн хуваарийн (cron) ажиллагаа нь зөвхөн "хяналт": гинж амьд байвал юу ч хийхгүй,
    гинж тасарсан бол л өөрөө ажиллаж гинжийг сэргээнэ.
  * Дараагийн ажиллагаа аль хэдийн хүлээгдэж байвал дахин асаахгүй -> хоёр гинж үүсэхгүй,
    санамсаргүй хоёр болсон ч дараагийн шилжилтээр нэг болж нийлнэ.
  * Алдаагаар хурдан унасан бол 20 минут хүлээгээд асаана -> тасралтгүй алдааны давталт үүсэхгүй.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
REPO = os.environ.get("GITHUB_REPOSITORY", "")
TOKEN = os.environ.get("GH_TOKEN", "")
RUN_ID = int(os.environ.get("GITHUB_RUN_ID") or 0)
EVENT = os.environ.get("GITHUB_EVENT_NAME", "")
REF = os.environ.get("CHAIN_REF") or os.environ.get("GITHUB_REF_NAME") or "main"
WORKFLOW = os.environ.get("CHAIN_WORKFLOW", "comment2tg.yml")

STALE_SECONDS = 3 * 3600       # үүсээд 3 цаг болсон хэрнээ дуусаагүй ажиллагааг гацсан гэж үзнэ
GAP_OK = 5 * 60                # амжилттай дууссан бол дараагийнхыг асаах хамгийн бага завсар
GAP_FAILED = 20 * 60           # алдаагаар дууссан бол (давталтаас сэргийлж) илүү удаан хүлээнэ


def api(method, path, body=None):
    headers = {"Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "comment2tg-chain"}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def _ts(iso):
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def other_active_runs(now=None):
    """Энэ workflow-ийн дуусаагүй (дараалалд буй / ажиллаж буй) БУСАД ажиллагаанууд."""
    now = now or time.time()
    res = api("GET", "/repos/%s/actions/workflows/%s/runs?per_page=50" % (REPO, WORKFLOW))
    out = []
    for r in (res or {}).get("workflow_runs", []):
        if r.get("id") == RUN_ID or r.get("status") == "completed":
            continue
        try:
            if now - _ts(r["created_at"]) > STALE_SECONDS:
                continue
        except Exception:
            pass
        out.append(r)
    return out


def write_output(**kv):
    lines = "".join("%s=%s\n" % (k, v) for k, v in kv.items())
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(lines)
    sys.stdout.write(lines)


def decide_go(event, runs, run_id):
    """
    Цагийн хуваарийн ажиллагаа: өөр амьд ажиллагаа байвал (гинж эсвэл өмнө нь эхэлсэн хяналт)
    алгасна. Бусад (гинж, гараар, код шинэчлэгдсэн push) үргэлж ажиллана - зэрэг ажиллахыг
    workflow-ийн concurrency хориглоно.
    """
    if event != "schedule":
        return True, ""
    alive = [r for r in runs if r.get("event") != "schedule" or (r.get("id") or 0) < run_id]
    if alive:
        return False, "гинж ажиллаж байна (#%s, %s)" % (alive[0].get("run_number"), alive[0].get("status"))
    return True, "гинж тасарсан байна -> энэ ажиллагаа сэргээнэ"


def successor(runs):
    """Дараагийн ажиллагаа аль хэдийн байгаа эсэх (хяналтын cron ажиллагааг тооцохгүй)."""
    for r in runs:
        if r.get("event") != "schedule":
            return r
    return None


def cmd_check():
    started = int(time.time())
    try:
        runs = other_active_runs() if EVENT == "schedule" else []
        go, why = decide_go(EVENT, runs, RUN_ID)
    except Exception as e:
        # Шалгаж чадаагүй бол ажиллуулна: давхар ажиллахыг concurrency хориглоно
        go, why = True, "шалгаж чадсангүй (%s) -> ажиллуулна" % e
    print("Үйл явдал: %s. %s" % (EVENT or "?", why or "ажиллуулна"))
    write_output(go="true" if go else "false", start=started)
    return 0


def cmd_next(sleep=time.sleep):
    start = int(os.environ.get("START") or 0)
    result = os.environ.get("RESULT", "")
    gap = GAP_OK if result == "success" else GAP_FAILED
    elapsed = time.time() - start if start else 10 ** 9
    if elapsed < gap:
        wait = int(gap - elapsed)
        print("Ажиллагаа %d секунд л үргэлжилсэн (үр дүн: %s) -> %d секунд хүлээгээд дараагийнхыг асаана"
              % (elapsed, result or "?", wait))
        sleep(wait)
    for attempt in range(1, 7):
        try:
            nxt = successor(other_active_runs())
            if nxt:
                print("Дараагийн ажиллагаа аль хэдийн байна (#%s, %s) -> дахин асаах шаардлагагүй"
                      % (nxt.get("run_number"), nxt.get("status")))
                return 0
            api("POST", "/repos/%s/actions/workflows/%s/dispatches" % (REPO, WORKFLOW), {"ref": REF})
            print("Дараагийн ажиллагааг асаалаа (%s)" % REF)
            return 0
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                detail = ""
            print("! %d-р оролдлого: HTTP %s %s" % (attempt, e.code, detail))
        except Exception as e:
            print("! %d-р оролдлого: %s" % (attempt, e))
        sleep(30)
    print("! Дараагийн ажиллагааг асааж чадсангүй. Хагас цаг тутмын хяналт гинжийг сэргээнэ.")
    return 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "check":
        sys.exit(cmd_check())
    if cmd == "next":
        sys.exit(cmd_next())
    print(__doc__)
    sys.exit(2)
