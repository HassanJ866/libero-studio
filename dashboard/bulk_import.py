"""Sequential, resumable demo-0 ingestion through Alchemy into Mosaico."""
import json
import subprocess
import sys
import time
import shutil
from pathlib import Path
root=Path(__file__).resolve().parent
output=root/"runs"/"demo0"
output.mkdir(parents=True,exist_ok=True)
statefile=output/"progress.json"
state=json.loads(statefile.read_text()) if statefile.exists() else {}
tasks=json.loads((root/"libero_suites.json").read_text())
def save():
    temp=statefile.with_suffix(".tmp")
    temp.write_text(json.dumps(state,indent=2),encoding="utf8")
    temp.replace(statefile)
    lines=["# LIBERO demo 0 import", "", "Each task imports original observations, images, actions and simulator states through Alchemy into Mosaico.", "", "| Suite | Task | Import status | Mosaico sequence |", "|---|---|---|---|"]
    for suite,names in tasks.items():
        if suite=="libero_90":continue
        for task in names:
            entry=state.get(suite+"/"+task,{})
            lines.append("| "+("LIBERO-Long" if suite=="libero_10" else suite)+" | "+task+" | "+entry.get("status","Pending")+" | "+entry.get("name","—")+" |")
    temp=output/"updates_table.tmp"
    temp.write_text("\n".join(lines)+"\n",encoding="utf8")
    temp.replace(output/"updates_table.md")
save()
for suite,names in tasks.items():
    if suite=="libero_90":continue
    for task in names:
        key=suite+"/"+task
        if state.get(key,{}).get("status")=="Imported":continue
        state[key]={"status":"Fetching and importing"};save()
        for attempt in range(3):
            request=dict(view="remote_import",suite=suite,task=task,demo="demo_0",host="mosaicod",port=6726)
            proc=subprocess.run(["docker","exec","-i","mosaico-libero-client","python","-B","/repo/dashboard/remote.py"],input=json.dumps(request),text=True,capture_output=True,timeout=1800,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            with (output/"import.log").open("a") as log:
                log.write(key+"\n"+proc.stdout+proc.stderr+"\n")
            result=next((line.split("=",1)[1] for line in proc.stdout.splitlines() if line.startswith("REMOTE_RESULT=")),None)
            if proc.returncode==0 and result:
                state[key]={"status":"Imported",**json.loads(result)};break
            state[key]={"status":"Retry "+str(attempt+1)};save()
            time.sleep(2)
        else:
            state[key]={"status":"Failed — see import.log"}
        save()
        cache=Path.home()/".cache"/"mosaico-libero"/"remote"/suite/task
        expected=(Path.home()/".cache"/"mosaico-libero"/"remote").resolve()
        if cache.exists() and cache.resolve().is_relative_to(expected):
            shutil.rmtree(cache)
