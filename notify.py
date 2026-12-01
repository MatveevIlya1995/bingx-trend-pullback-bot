"""
GitHub-issue notifications (added 2026-12-01). GitHub emails / pushes a
notification to the repo owner for every new issue and comment, so problems
reach you without any extra account or token.

    python3 notify.py post --status <job status>   # after each bot cycle (bot.yml)
    python3 notify.py watchdog                     # hourly: has the bot stopped running? (watchdog.yml)
    python3 notify.py golive golive_report.md      # Saturday go-live check (golive.yml)
    python3 notify.py count-alerts                 # prints the number of open 'Bot alert' issues

Alerts go to ONE open issue labelled "bot-alert" (created when needed);
each new problem is a comment. The same message is repeated at most every
12 hours. Close the issue once dealt with -- the next problem opens a new one.
Needs GITHUB_TOKEN (with issues: write) and GITHUB_REPOSITORY.
"""
import datetime
import json
import os
import sys
import urllib.request

API = "https://api.github.com"
REPO = os.environ.get("GITHUB_REPOSITORY", "MatveevIlya1995/bingx-trend-pullback-bot")
LABEL = "bot-alert"
REPEAT_HOURS = 12
RUN_URL = (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{REPO}/actions/runs/"
           f"{os.environ.get('GITHUB_RUN_ID', '')}")


def gh(method, path, body=None):
    req = urllib.request.Request(API + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                                          "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
        return json.loads(data) if data else None


def open_alert_issues():
    return [i for i in gh("GET", f"/repos/{REPO}/issues?state=open&labels={LABEL}&per_page=50")
            if "pull_request" not in i]


def send_alerts(messages):
    if not messages:
        return
    issues = open_alert_issues()
    now = datetime.datetime.now(datetime.timezone.utc)
    if issues:
        num = issues[0]["number"]
        recent = gh("GET", f"/repos/{REPO}/issues/{num}/comments?per_page=100")
        cutoff = now - datetime.timedelta(hours=REPEAT_HOURS)
        created = datetime.datetime.fromisoformat(issues[0]["created_at"].replace("Z", "+00:00"))
        recent_text = (issues[0].get("body") or "") if created >= cutoff else ""
        recent_text += "\n".join(c["body"] for c in recent
                                 if datetime.datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")) >= cutoff)
        new = [m for m in messages if m[:70] not in recent_text]   # same problem = same start
        if not new:
            print("[notify] all alerts already reported in the last 12h.")
            return
        gh("POST", f"/repos/{REPO}/issues/{num}/comments",
           {"body": "\n".join(f"- {m}" for m in new) + f"\n\n[Run]({RUN_URL})"})
        print(f"[notify] commented on #{num}: {len(new)} alert(s).")
    else:
        try:
            gh("POST", f"/repos/{REPO}/labels", {"name": LABEL, "color": "d73a4a",
                                                 "description": "Problems reported by the trading bot"})
        except Exception:
            pass   # label exists
        i = gh("POST", f"/repos/{REPO}/issues",
               {"title": "Bot alert", "labels": [LABEL],
                "body": "\n".join(f"- {m}" for m in messages) + f"\n\n[Run]({RUN_URL})\n\n"
                        "Close this issue once dealt with; the next problem opens a new one."})
        print(f"[notify] opened #{i['number']}.")


def cmd_post(status):
    msgs = []
    path = os.environ.get("ALERTS_FILE", "alerts_out.txt")
    if os.path.exists(path):
        for ln in open(path):
            try:
                a = json.loads(ln)
                msgs.append(f"**{a['kind']}**: {a['message']}")
            except ValueError:
                pass
    if status and status != "success" and not any(m.startswith("**crash**") for m in msgs):
        msgs.append(f"**run failed**: the bot cycle ended with status '{status}' -- see the run log.")
    send_alerts(list(dict.fromkeys(msgs)))


def cmd_watchdog(max_gap_min=60):
    runs = gh("GET", f"/repos/{REPO}/actions/workflows/bot.yml/runs?per_page=5")["workflow_runs"]
    now = datetime.datetime.now(datetime.timezone.utc)
    last = max((datetime.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) for r in runs), default=None)
    gap = (now - last).total_seconds() / 60 if last else 1e9
    print(f"[watchdog] last bot run {gap:.0f} min ago.")
    if gap > max_gap_min:
        send_alerts([f"**missed runs**: the bot hasn't run since {last:%Y-%m-%d %H:%M} UTC ({gap / 60:.1f} h). "
                     "Check the cron-job.org job (it may be disabled or its GitHub token expired)."
                     if last else "**missed runs**: no bot runs found."])


def cmd_golive(report_path):
    body = open(report_path).read()
    title = body.splitlines()[0].lstrip("# ").replace("**", "")
    i = gh("POST", f"/repos/{REPO}/issues", {"title": title, "body": body + f"\n\n[Run]({RUN_URL})"})
    print(f"[notify] go-live report posted as #{i['number']}.")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "post":
        st = sys.argv[sys.argv.index("--status") + 1] if "--status" in sys.argv else ""
        cmd_post(st)
    elif cmd == "watchdog":
        cmd_watchdog()
    elif cmd == "golive":
        cmd_golive(sys.argv[2])
    elif cmd == "count-alerts":
        print(len(open_alert_issues()))
    else:
        sys.exit(__doc__)
