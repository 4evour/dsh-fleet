# 自动跟进 !1222 流水线：等 build-test 成功后自动点 es9/doris，并汇总结果
$ErrorActionPreference = 'Continue'
$log = Join-Path (Split-Path -Parent $PSScriptRoot) 'state\mr1222-r12\pipeline-watch.log'
function Log([string]$m) { Add-Content -Path $log -Value ("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $m) -Encoding utf8 }

$repo = 'D:\backend\.wt-r3'
$py = @'
import json, urllib.request, subprocess, sys, time
repo = r"D:\backend\.wt-r3"
u = subprocess.check_output(["git","-C",repo,"remote","get-url","origin"]).decode().strip()
tok = u.split("oauth2:")[1].split("@")[0]
pid = "fofa%2Fcore%2Fbackend%2Fbackend"

def get(path):
    req = urllib.request.Request("https://git.gobies.org/api/v4/projects/%s/%s" % (pid, path),
                                 headers={"PRIVATE-TOKEN": tok})
    return json.load(urllib.request.urlopen(req, timeout=40))

def play(jid):
    req = urllib.request.Request("https://git.gobies.org/api/v4/projects/%s/jobs/%d/play" % (pid, jid),
                                 data=b"", method="POST", headers={"PRIVATE-TOKEN": tok})
    d = json.load(urllib.request.urlopen(req, timeout=40))
    print("played", d["name"], "->", d["status"])

pipeline = int(sys.argv[1])
deadline = time.time() + 45 * 60
played = set()
while time.time() < deadline:
    try:
        jobs = {j["name"]: j for j in get("pipelines/%d/jobs?per_page=100" % pipeline)}
    except Exception as exc:
        print("poll error:", exc); time.sleep(30); continue
    build = jobs.get("build-test-slot-0")
    print("build-test:", build["status"] if build else None,
          "| es9:", jobs.get("integration-test-es9", {}).get("status"),
          "| mixed:", jobs.get("integration-test-mixed", {}).get("status"),
          "| doris:", jobs.get("integration-test-doris", {}).get("status"))
    if build and build["status"] == "success":
        for name in ("integration-test-es9", "integration-test-doris"):
            j = jobs.get(name)
            if j and j["status"] == "manual" and j["id"] not in played:
                try:
                    play(j["id"]); played.add(j["id"])
                except Exception as exc:
                    print("play error", name, exc)
    if build and build["status"] in ("failed", "canceled"):
        print("build-test ended:", build["status"]); break
    done = all(jobs.get(n, {}).get("status") in ("success", "failed", "canceled", "skipped")
               for n in ("integration-test-es9", "integration-test-mixed", "integration-test-doris"))
    if done:
        print("ALL INTEGRATION JOBS SETTLED")
        break
    time.sleep(45)
'@
$pyPath = Join-Path (Split-Path -Parent $PSScriptRoot) 'state\mr1222-r12\watch_pipeline.py'
Set-Content -Path $pyPath -Value $py -Encoding utf8
Log ("watcher started for pipeline " + $args[0])
python $pyPath $args[0] *>> $log
Log "watcher exited"
